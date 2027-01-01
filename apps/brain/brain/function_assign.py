"""Function assignment for sources, chunks and entities (repair plan C2).

A passage is sorted just before its costly reading (``sort_passage``, #3115). Job
``function_assign`` (queued after ``resolve``) classifies every chunk still unsorted against the curated function list (``cmap.function``, repair C1) with a model
call on the flat seat — multi-label, 0–3 functions with weights — then rolls
the chunk rows up: a source's functions are the weighted union of its chunks'
rows, an entity's functions are the weighted union of the chunks that mention
it, so a hand-off step mentioned in two functions' passages carries both.

Two strong priors shape each chunk's assignment and must not blindly steer it:
``cmap.source.department_hint`` and the speaker's profile department
(``cmap.employee_flags.department``, matched through the C1 aliases). They
augment the model's evidence — they add their function and lift a weak weight
— but they never remove or cap a function the passage clearly belongs to
(``test_hint_is_prior_not_override``).

``origin='admin'`` rows (set on the source and entity pages) are never
overwritten: every re-run replaces only the ``origin='auto'`` rows. Chunks are
classified once per prompt (``cmap.extraction`` stage ``'function'`` marks it,
like the relations pass), so re-runs are cheap and a job retry resumes where
it stopped. Model ids never appear here; the flat seat decides.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from psycopg.types.json import Json

from brain import reuse
from brain.config import Settings, get_settings
from brain.db import bulk_read, get_pool, insert_job, uuid_ranges
from brain.decisions import decision_model, decisions_available, post_decision
from brain.extract.designflow_licensing import LICENSING_FUNCTION_KEY
from brain.extract.designflow_licensing import ORIGIN as DESIGNFLOW_LICENSING_ORIGIN
from brain.llm import message_content, model_now
from brain.read.writer import certain_locator, earlier_passages, messages_of
from brain.route_guard import _norm_model
from brain.seats import message_relations_chosen, screen_only, stage_model
from brain.stage_chat import stage_chat

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "function_assign.md"
B1_SEED_PATH = Path(__file__).resolve().parents[1] / "eval" / "questions.b1.json"
_ACTIVE_FUNCTION_SEAT: ContextVar[tuple[str, str] | None] = ContextVar(
    "active_function_seat", default=None
)

# A prior (department hint, speaker's profile department) is strong enough to
# supply a function the model missed and to lift a weak weight to this floor —
# but never to remove or cap the model's own evidence.
PRIOR_WEIGHT = 0.5
MAX_MODEL_FUNCTIONS = 3
MAX_TOKENS = 2000
ENTITY_FUNCTION_BATCH_SIZE = 5_000
# Past this many noted changes a full recount is cheaper than holding them all.
FULL_ABOVE_CHANGES = 200_000
# A source whose chunks carry no function at all still lands in one function
# (the live gate is "every source has >= 1 function"); this is the vocabulary's
# company-wide bucket, written at a low weight and logged, never silent.
FALLBACK_FUNCTION_KEY = "executive-company-wide"
FALLBACK_WEIGHT = 0.3

PROJECTION = "id::text, key, name, description, aliases"


class FunctionAssignError(RuntimeError):
    """Raised when the assignment stage cannot finish."""


def load_functions(conn: Any) -> list[dict[str, Any]]:
    """The active function vocabulary, curated rows first."""
    rows = conn.execute(
        f"SELECT {PROJECTION} FROM cmap.function WHERE active ORDER BY sort, name"
    ).fetchall()
    return [
        {
            "id": row[0],
            "key": row[1],
            "name": row[2],
            "description": row[3],
            "aliases": list(row[4] or []) if len(row) > 4 else [],
        }
        for row in rows
    ]


def function_for_label(conn: Any, label: str) -> dict[str, Any] | None:
    """The function a department/title label maps to, via the C1 vocabulary.

    Case-insensitive exact match on the function's name, key or any alias
    (``cmap.function.aliases`` holds the Department names and hints the seed
    was clustered from). Returns the first curated match, else None.
    """
    cleaned = (label or "").strip()
    if not cleaned:
        return None
    row = conn.execute(
        f"SELECT {PROJECTION} FROM cmap.function WHERE active AND ("
        " lower(btrim(name)) = lower(%s) OR key = lower(%s) OR EXISTS ("
        "   SELECT 1 FROM unnest(aliases) a WHERE lower(btrim(a)) = lower(%s))) "
        "ORDER BY sort LIMIT 1",
        (cleaned, cleaned, cleaned),
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row[0],
        "key": row[1],
        "name": row[2],
        "description": row[3],
        "aliases": list(row[4] or []) if len(row) > 4 else [],
    }


def load_function_assign_prompt() -> str:
    """Return the runtime prompt text (plan §8: prompts live in Markdown)."""
    return PROMPT_PATH.read_text(encoding="utf-8")


def function_assign_prompt_hash() -> str:
    """Hash of the prompt file, recorded on every extraction row."""
    prompt_sha = hashlib.sha256(
        load_function_assign_prompt().encode("utf-8")
    ).hexdigest()
    return hashlib.sha256(f"function_assign:{prompt_sha}".encode()).hexdigest()


def _function_prompt_entry(item: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "key": item["key"],
        "name": item["name"],
        "description": item["description"],
    }
    aliases = [
        str(alias).strip()
        for alias in (item.get("aliases") or [])
        if str(alias).strip()
    ]
    if aliases:
        entry["aliases"] = aliases
    return entry


def build_prompt(chunk_text: str, functions: list[dict[str, Any]]) -> str:
    """Fill ``prompts/function_assign.md`` for one chunk."""
    functions_json = json.dumps(
        [_function_prompt_entry(item) for item in functions],
        ensure_ascii=False,
    )
    return (
        load_function_assign_prompt()
        .replace("{{functions_json}}", functions_json)
        .replace("{{chunk_text}}", chunk_text)
    )


def message_function_seat(settings: Settings) -> tuple[str, str | None]:
    """(stage, model) for message-source function sorting (#607 step 2.5, rule L9).

    POP Admin uses the message-function seat with a flat fallback. Legacy
    configurations may still use the qualified step 2.3 message-relations model.
    """
    if chosen := stage_model(settings, "message_function"):
        return "message_function", chosen
    if not screen_only(settings) and message_relations_chosen(settings):
        return "relations_messages", stage_model(settings, "relations_messages")
    return "flat", stage_model(settings, "flat")


def message_function_model(settings: Settings) -> str | None:
    """The model of ``message_function_seat``."""
    return message_function_seat(settings)[1]


def _post_chat(
    messages: list[dict[str, Any]], settings: Settings, max_tokens: int = MAX_TOKENS
) -> dict[str, Any]:
    """POST one flat-seat (or message-seat) chat-completions request in JSON mode."""
    stage, model = _ACTIVE_FUNCTION_SEAT.get() or ("flat", stage_model(settings, "flat"))
    if model is None:
        raise FunctionAssignError(
            "no model on the flat seat (BRAIN_FLAT_MODEL / BRAIN_FRONTIER_MODEL)"
        )
    return stage_chat(
        stage,
        messages,
        settings,
        model=model,
        max_tokens=max_tokens,
        response_format={"type": "json_object"},
        timeout=180.0,
        error_cls=FunctionAssignError,
        label="flat function assign",
    )


def decision_function_criteria(functions: list[dict[str, Any]]) -> dict[str, str]:
    """Build OpenRouter Decisions ``criteria`` map from active ``cmap.function`` rows."""
    criteria: dict[str, str] = {}
    for item in functions:
        desc = str(item.get("description") or "").strip()
        name = str(item.get("name") or "").strip()
        aliases = [
            str(alias).strip()
            for alias in (item.get("aliases") or [])
            if str(alias).strip()
        ]
        rubric = f"{name}: {desc}" if name and desc else (desc or name)
        if aliases:
            rubric = f"{rubric} Aliases: {', '.join(aliases)}."
        criteria[str(item["key"])] = rubric
    return criteria


def scores_to_weights(
    scores: dict[str, Any],
    known: dict[str, str],
    *,
    threshold: float,
    max_functions: int = MAX_MODEL_FUNCTIONS,
) -> dict[str, float]:
    """Convert probability scores into at most ``max_functions`` strongest function weights."""
    picked: dict[str, float] = {}
    for key, raw in (scores or {}).items():
        skey = str(key).strip()
        weight = _weight(raw)
        if skey not in known or weight is None or weight < threshold:
            continue
        picked[skey] = weight
    if len(picked) > max_functions:
        strongest = sorted(picked, key=picked.get, reverse=True)[:max_functions]
        picked = {key: picked[key] for key in strongest}
    return picked


def _decision_questions(functions: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "primary_function": {
            "type": "choice",
            "instructions": "Pick the business function most relevant to this passage.",
            "criteria": decision_function_criteria(functions),
        }
    }


def _call_decision_classify(
    chunk_text: str, functions: list[dict[str, Any]], settings: Settings
) -> tuple[dict[str, Any], str] | None:
    """Classify chunk functions via OpenRouter Decisions; return None to fall back."""
    if not decisions_available(settings):
        return None
    try:
        raw = post_decision(
            chunk_text,
            _decision_questions(functions),
            settings=settings,
            error_cls=FunctionAssignError,
            label="function assign",
        )
    except FunctionAssignError as exc:
        logger.warning(
            "decision function assign failed (%s); falling back to chat model",
            exc,
        )
        return None
    probs = ((raw.get("answers") or {}).get("primary_function") or {}).get(
        "probabilities"
    )
    if not isinstance(probs, dict):
        return None
    return probs, (decision_model(settings) or "decision")


def _weight(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return min(1.0, max(0.0, number))


def validate_response(
    payload: dict[str, Any], known: dict[str, str]
) -> dict[str, float]:
    """Keep the model's 0–3 known function keys with clamped weights.

    ``known`` maps function key -> function id. Unknown keys and malformed
    weights are dropped; more than three picks keep the three strongest.
    """
    picked: dict[str, float] = {}
    for item in payload.get("functions") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        weight = _weight(item.get("weight"))
        if key not in known or weight is None or key in picked:
            continue
        picked[key] = weight
    if len(picked) > MAX_MODEL_FUNCTIONS:
        strongest = sorted(picked, key=picked.get, reverse=True)[:MAX_MODEL_FUNCTIONS]
        picked = {key: picked[key] for key in strongest}
    return picked


def merge_priors(
    evidence: dict[str, float], priors: dict[str, float]
) -> dict[str, float]:
    """Fold the strong priors into the model's evidence.

    The prior is a prior, not an override: it adds its function when the model
    found none of it and lifts a weaker weight up to its own, but it never
    removes or caps a function the passage's evidence supports.
    """
    merged = dict(evidence)
    for key, prior in priors.items():
        merged[key] = max(merged.get(key, 0.0), prior)
    return merged


def _parse_response(body: dict[str, Any]) -> dict[str, Any]:
    raw = message_content(body)
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise FunctionAssignError("function assign response is not JSON") from exc
    if not isinstance(payload, dict):
        raise FunctionAssignError("function assign response is not a JSON object")
    return payload


def _answers_now(settings: Settings) -> str:
    """The model whose departments a later version of a conversation may use."""
    if decisions_available(settings):
        return decision_model(settings) or ""
    stage, model = message_function_seat(settings)
    return model_now(settings, stage, model) if model else ""


def _question(
    chunk_text: str, functions: list[dict[str, Any]], settings: Settings, now: str
) -> str:
    """The fingerprint of what ``now`` is asked, departments included."""
    if decisions_available(settings):
        return reuse.question(now, [chunk_text, _decision_questions(functions)])
    return reuse.question(now, build_prompt(chunk_text, functions))


def _evidence(
    answer: dict[str, Any], known: dict[str, str], settings: Settings
) -> dict[str, float]:
    """The departments a model's own answer names, before any prior is added."""
    if "scores" in answer:
        return scores_to_weights(
            answer["scores"], known, threshold=settings.brain_decision_function_threshold
        )
    return validate_response(answer, known)


def _with_donors(
    conn: Any,
    pending: list[dict[str, Any]],
    functions: list[dict[str, Any]],
    prompt_hash: str,
    settings: Settings,
) -> list[dict[str, Any]]:
    """The passages, each with the answer an earlier version of its conversation has."""
    known = {item["key"]: item["id"] for item in functions}
    now = _answers_now(settings)  # once for the whole run
    asked = {
        item["chunk_id"]: (item["text"], _question(item["text"], functions, settings, now))
        for item in pending
        if now and item["origin"] and item["origin"] != DESIGNFLOW_LICENSING_ORIGIN
    }
    donors = reuse.find(
        conn, "function", prompt_hash, now, asked,
        lambda donor: set(_evidence(donor.answer, known, settings)),
    )
    return [{**item, "donor": donors.get(item["chunk_id"]), "now": now} for item in pending]


def _classify_chunk_with_model(
    chunk_text: str,
    functions: list[dict[str, Any]],
    priors: dict[str, float],
    settings: Settings,
    *,
    origin: str | None = None,
    reply: dict[str, Any] | None = None,
    now: str = "",
) -> tuple[dict[str, float], str]:
    """The passage's departments and the model that named them.

    ``reply`` gets what a later version needs to use a whole answer of ``now`` again.
    """
    known = {item["key"]: item["id"] for item in functions}
    if not known:
        raise FunctionAssignError("no active functions to classify against")
    if origin == DESIGNFLOW_LICENSING_ORIGIN:
        weights = (
            {LICENSING_FUNCTION_KEY: 1.0} if LICENSING_FUNCTION_KEY in known else {}
        )
        return weights, "deterministic"
    decision_res = _call_decision_classify(chunk_text, functions, settings)
    if decision_res is not None:
        scores, used_model = decision_res
        answer: dict[str, Any] = {"scores": scores}
        if reply is not None and scores:
            reply.update(question=_question(chunk_text, functions, settings, now), answer=answer)
        return merge_priors(_evidence(answer, known, settings), priors), used_model

    stage, chosen_model = (
        message_function_seat(settings) if origin else ("flat", stage_model(settings, "flat"))
    )
    if chosen_model is None:
        raise FunctionAssignError(
            "no model on the flat seat (BRAIN_FLAT_MODEL / BRAIN_FRONTIER_MODEL)"
        )
    token = _ACTIVE_FUNCTION_SEAT.set((stage, chosen_model))
    try:
        body = _post_chat(
            [{"role": "user", "content": build_prompt(chunk_text, functions)}],
            settings,
        )
    finally:
        _ACTIVE_FUNCTION_SEAT.reset(token)
    answer = _parse_response(body)
    if (
        reply is not None
        and not decisions_available(settings)  # else this model only stood in
        and isinstance(answer.get("functions"), list)
        and reuse.is_whole(body, chosen_model, now)
    ):
        reply.update(
            question=_question(chunk_text, functions, settings, now),
            answer={"functions": answer["functions"]},
        )
    evidence = validate_response(answer, known)
    # A refused call is answered by the backup: credit the model that did the work.
    answered_by = str(body.get("model") or chosen_model)
    if _norm_model(answered_by) == _norm_model(chosen_model):
        answered_by = chosen_model
    return merge_priors(evidence, priors), answered_by


def _speaker_priors(conn: Any, speaker: str | None) -> dict[str, float]:
    """The speaker's profile department as a prior (transcript chunks)."""
    if not speaker or not speaker.strip():
        return {}
    priors: dict[str, float] = {}
    rows = conn.execute(
        "SELECT DISTINCT f.department FROM public.employees e "
        "JOIN cmap.employee_flags f ON f.employee_id = e.id "
        "WHERE lower(btrim(e.name)) = lower(btrim(%s))",
        (speaker,),
    ).fetchall()
    for (department,) in rows:
        function = function_for_label(conn, str(department or ""))
        if function is not None:
            priors[function["key"]] = PRIOR_WEIGHT
    return priors


def _hint_prior(conn: Any, department_hint: str | None) -> dict[str, float]:
    """The source's ``department_hint`` as a prior."""
    function = function_for_label(conn, department_hint or "")
    return {function["key"]: PRIOR_WEIGHT} if function else {}


# One function_assign job classifies at most this many chunks, then queues the
# next batch. Loading every unclassified chunk (~100k rows of text) in one
# sorted query held a pooled slot for minutes and saturated disk IO (#768).
PENDING_BATCH = 500
PENDING_STATEMENT_TIMEOUT = "60s"
# #1921: with few chunks pending, a 1/32 slice took 66-86 s under load.
PENDING_SLICES = 256


def _with_speakers(conn: Any, rows: list[Any]) -> list[dict[str, Any]]:
    """The passages to classify, each with its speaker only when all of it is theirs.

    A passage stores the sender of its first message; the department of that
    person says nothing about what the others in it wrote (#2764).
    """
    before = earlier_passages(conn, [row[0] for row in rows]) if rows else {}
    messages = messages_of(conn, [row[5] for row in rows]) if rows else {}
    return [
        {
            "chunk_id": row[0],
            "text": row[1],
            "speaker": (
                certain_locator(
                    row[2], row[1], before=before.get(row[0], ()), messages=messages.get(row[5])
                )
                or {}
            ).get("speaker"),
            "department_hint": row[3],
            "origin": row[4],
            "source_id": row[5],
        }
        for row in rows
    ]


def _pending_chunks(
    conn: Any, prompt_hash: str, limit: int = PENDING_BATCH
) -> list[dict[str, Any]]:
    """Up to ``limit`` chunks with no classifier run for this prompt.

    Walk UUID index ranges from a random one, reading only ids until ``limit``
    pending rows are found; fetch chunk text only for that bounded set. Always
    starting at the first range left the last ones waiting for good (#1920).
    """
    conn.execute(f"SET LOCAL statement_timeout = '{PENDING_STATEMENT_TIMEOUT}'")
    pending_ids: list[str] = []
    ranges = uuid_ranges(PENDING_SLICES)
    first = random.randrange(len(ranges))
    for lo, hi in ranges[first:] + ranges[:first]:
        remaining = limit - len(pending_ids)
        if remaining <= 0:
            break
        # Two plain index reads, compared here: as one NOT EXISTS, Postgres
        # re-read the whole range for every chunk (16 million page visits, #1920).
        chunks = conn.execute(
            "SELECT c.id::text FROM cmap.chunk c "
            "WHERE c.id >= %s::uuid AND c.id <= %s::uuid ORDER BY c.id",
            (lo, hi),
        ).fetchall()
        done = {
            row[0]
            for row in conn.execute(
                "SELECT e.chunk_id::text FROM cmap.extraction e "
                "WHERE e.stage = 'function' AND e.prompt_hash = %s "
                "AND e.chunk_id >= %s::uuid AND e.chunk_id <= %s::uuid",
                (prompt_hash, lo, hi),
            ).fetchall()
        }
        pending_ids.extend([row[0] for row in chunks if row[0] not in done][:remaining])
    rows = []
    if pending_ids:
        rows = conn.execute(
            "SELECT c.id::text, c.text, c.locator, s.department_hint, s.origin, "
            "c.source_id::text FROM cmap.chunk c "
            "JOIN cmap.source s ON s.id = c.source_id "
            "WHERE c.id = ANY(%s::uuid[]) ORDER BY c.id",
            (pending_ids,),
        ).fetchall()
    pending = _with_speakers(conn, rows)
    # No finally: after a failed statement the rollback restores the limit, and
    # resetting it here would replace the real error with "transaction aborted".
    conn.execute("SET LOCAL statement_timeout = DEFAULT")
    return pending


def _pending_chunks_for_sources(
    conn: Any, prompt_hash: str, source_ids: list[str]
) -> list[dict[str, Any]]:
    """Unclassified chunks belonging only to ``source_ids``."""
    rows = conn.execute(
        "SELECT c.id::text, c.text, c.locator, s.department_hint, s.origin, s.id::text "
        "FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
        "WHERE c.source_id = ANY(%s::uuid[]) "
        "AND NOT EXISTS (SELECT 1 FROM cmap.extraction e "
        "  WHERE e.chunk_id = c.id AND e.stage = 'function' AND e.prompt_hash = %s) "
        "ORDER BY s.created_at, c.ordinal",
        (source_ids, prompt_hash),
    ).fetchall()
    return _with_speakers(conn, rows)


def _write_chunk_functions(
    conn: Any,
    chunk_id: str,
    weights: dict[str, float],
    known: dict[str, str],
    prompt_hash: str,
    model: str,
    payload: dict[str, Any],
) -> bool:
    """Store one chunk's auto rows and its classifier marker.

    False when the passage was removed since it was listed (its source was
    rebuilt); the new passages are picked up by the next run.

    Only ``origin='auto'`` rows are replaced; a pair the admin has set keeps
    its admin row untouched (``test_admin_assignment_survives_rerun``).
    """
    if not conn.execute(
        "SELECT 1 FROM cmap.chunk WHERE id = %s FOR KEY SHARE", (chunk_id,)
    ).fetchone():
        return False
    conn.execute(
        "DELETE FROM cmap.chunk_function WHERE chunk_id = %s AND origin = 'auto'",
        (chunk_id,),
    )
    for key, weight in weights.items():
        conn.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
            "VALUES (%s, %s, %s, 'auto') "
            "ON CONFLICT (chunk_id, function_id) DO NOTHING",
            (chunk_id, known[key], weight),
        )
    conn.execute(
        "DELETE FROM cmap.extraction WHERE chunk_id = %s AND stage = 'function' "
        "AND prompt_hash <> %s",
        (chunk_id, prompt_hash),
    )
    conn.execute(
        "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
        "VALUES (%s, 'function', %s, %s, %s) "
        "ON CONFLICT (chunk_id, stage, prompt_hash) DO NOTHING",
        (chunk_id, prompt_hash, model, Json(payload)),
    )
    return True


def _aggregate_sources(conn: Any, known: dict[str, str]) -> int:
    """Recompute every source's auto rows as the weighted union of its chunks.

    Admin rows survive (``ON CONFLICT DO NOTHING``); a source left with no
    function at all falls back to the company-wide function, logged, so the
    live "every source has >= 1 function" gate holds.
    """
    # #1921: one pass over each table; slice-by-slice index probes took hours.
    with bulk_read(conn):
        rows = conn.execute(
            "SELECT ch.source_id::text, cf.function_id::text, max(cf.weight) "
            "FROM cmap.chunk ch JOIN cmap.chunk_function cf ON cf.chunk_id = ch.id "
            "GROUP BY ch.source_id, cf.function_id"
        ).fetchall()
    desired: dict[tuple[str, str], float] = {
        (str(source_id), str(function_id)): float(weight)
        for source_id, function_id, weight in rows
    }
    # Wait for in-flight source writers, then take a fresh READ COMMITTED
    # snapshot. Different function IDs cannot serialize through ON CONFLICT.
    conn.execute("LOCK TABLE cmap.source_function IN SHARE ROW EXCLUSIVE MODE")
    admin_keys: set[tuple[str, str]] = set()
    admin_sources: set[str] = set()
    existing_auto: dict[tuple[str, str], float] = {}
    for source_id, function_id, weight, origin in conn.execute(
        "SELECT source_id::text, function_id::text, weight, origin "
        "FROM cmap.source_function"
    ).fetchall():
        key = (str(source_id), str(function_id))
        if origin == "admin":
            admin_keys.add(key)
            admin_sources.add(str(source_id))
        elif origin == "auto":
            existing_auto[key] = float(weight)
    # A source with no row at all — no chunk function and no admin row — falls
    # back to the company-wide function so every source keeps >= 1 function.
    all_sources = {str(row[0]) for row in conn.execute("SELECT id::text FROM cmap.source").fetchall()}
    # Intake commits chunks separately. Re-read sources at risk of a stale
    # write (including unchanged fallbacks) after the long range scan.
    refresh = all_sources - {sid for sid, _ in desired} - admin_sources
    refresh.update(
        key[0]
        for key in desired.keys() | existing_auto.keys()
        if key not in admin_keys and desired.get(key) != existing_auto.get(key)
    )
    desired = {key: weight for key, weight in desired.items() if key[0] not in refresh}
    ids = sorted(refresh)
    for offset in range(0, len(ids), ENTITY_FUNCTION_BATCH_SIZE):
        for sid, fid, weight in conn.execute(
            "SELECT ch.source_id::text, cf.function_id::text, max(cf.weight) "
            "FROM cmap.chunk ch JOIN cmap.chunk_function cf ON cf.chunk_id = ch.id "
            "WHERE ch.source_id = ANY(%s::uuid[]) GROUP BY ch.source_id, cf.function_id",
            (ids[offset : offset + ENTITY_FUNCTION_BATCH_SIZE],),
        ).fetchall():
            desired[(sid, fid)] = float(weight)

    fallback_id = known.get(FALLBACK_FUNCTION_KEY)
    for sid in sorted(all_sources - {sid for sid, _ in desired} - admin_sources):
        if fallback_id is None:
            logger.warning(
                "source %s carried no function and %s is not in the vocabulary",
                sid,
                FALLBACK_FUNCTION_KEY,
            )
        else:
            desired[(sid, fallback_id)] = FALLBACK_WEIGHT
            if (sid, fallback_id) not in existing_auto:
                logger.warning(
                    "source %s carried no function; assigned %s at weight %.2f",
                    sid, FALLBACK_FUNCTION_KEY, FALLBACK_WEIGHT,
                )
    desired_auto = {key: weight for key, weight in desired.items() if key not in admin_keys}
    to_delete = [
        key
        for key in existing_auto
        if key not in desired_auto
    ]
    to_upsert = [
        (sid, fid, weight)
        for (sid, fid), weight in desired_auto.items()
        if (sid, fid) not in existing_auto or abs(existing_auto[(sid, fid)] - weight) > 1e-6
    ]
    with _own_writes(conn):
        for offset in range(0, len(to_delete), ENTITY_FUNCTION_BATCH_SIZE):
            batch = to_delete[offset : offset + ENTITY_FUNCTION_BATCH_SIZE]
            source_ids, function_ids = zip(*batch, strict=True)
            conn.execute(
                "DELETE FROM cmap.source_function sf USING "
                "unnest(%s::uuid[], %s::uuid[]) AS v(source_id, function_id) "
                "WHERE sf.source_id = v.source_id AND sf.function_id = v.function_id "
                "AND sf.origin = 'auto' "
                "AND NOT EXISTS ("
                "  SELECT 1 FROM cmap.chunk ch "
                "  JOIN cmap.chunk_function cf ON cf.chunk_id = ch.id "
                "  WHERE ch.source_id = sf.source_id AND cf.function_id = sf.function_id"
                ")",
                (list(source_ids), list(function_ids)),
            )
        for offset in range(0, len(to_upsert), ENTITY_FUNCTION_BATCH_SIZE):
            batch = to_upsert[offset : offset + ENTITY_FUNCTION_BATCH_SIZE]
            source_ids, function_ids, weights = zip(*batch, strict=True)
            conn.execute(
                "INSERT INTO cmap.source_function (source_id, function_id, weight, origin) "
                "SELECT v.source_id, v.function_id, v.weight, 'auto' "
                "FROM unnest(%s::uuid[], %s::uuid[], %s::real[]) AS v(source_id, function_id, weight) "
                "JOIN cmap.source s ON s.id = v.source_id "
                "FOR KEY SHARE OF s "
                "ON CONFLICT (source_id, function_id) DO UPDATE "
                "SET weight = EXCLUDED.weight WHERE cmap.source_function.origin = 'auto'",
                (list(source_ids), list(function_ids), list(weights)),
            )
    covered = conn.execute(
        "SELECT count(DISTINCT source_id) FROM cmap.source_function"
    ).fetchone()[0]
    return int(covered)


def _aggregate_entities(conn: Any) -> int:
    """Recompute every entity's auto rows from the chunks that mention it.

    An entity mentioned in chunks of two functions carries both — the
    hand-off case (``test_handoff_entity_in_two_functions``). Admin rows
    survive; entities with no matching chunks simply keep none.
    """
    with bulk_read(conn):
        rows = conn.execute(
            "SELECT m.entity_id::text, cf.function_id::text, max(cf.weight) "
            "FROM cmap.mention m JOIN cmap.chunk_function cf ON cf.chunk_id = m.chunk_id "
            "WHERE m.entity_id IS NOT NULL "
            "GROUP BY m.entity_id, cf.function_id"
        ).fetchall()
    desired: dict[tuple[str, str], float] = {
        (str(entity_id), str(function_id)): float(weight)
        for entity_id, function_id, weight in rows
    }
    admin_keys: set[tuple[str, str]] = set()
    existing_auto: dict[tuple[str, str], float] = {}
    for entity_id, function_id, weight, origin in conn.execute(
        "SELECT entity_id::text, function_id::text, weight, origin "
        "FROM cmap.entity_function"
    ).fetchall():
        key = (str(entity_id), str(function_id))
        if origin == "admin":
            admin_keys.add(key)
        elif origin == "auto":
            existing_auto[key] = float(weight)
    desired_auto = {key: weight for key, weight in desired.items() if key not in admin_keys}
    to_delete = [key for key in existing_auto if key not in desired_auto]
    to_upsert = [
        (eid, fid, weight)
        for (eid, fid), weight in desired_auto.items()
        if (eid, fid) not in existing_auto or abs(existing_auto[(eid, fid)] - weight) > 1e-6
    ]
    with _own_writes(conn):
        for offset in range(0, len(to_delete), ENTITY_FUNCTION_BATCH_SIZE):
            batch = to_delete[offset : offset + ENTITY_FUNCTION_BATCH_SIZE]
            entity_ids, function_ids = zip(*batch, strict=True)
            conn.execute(
                "DELETE FROM cmap.entity_function ef USING "
                "unnest(%s::uuid[], %s::uuid[]) AS v(entity_id, function_id) "
                "WHERE ef.entity_id = v.entity_id AND ef.function_id = v.function_id "
                "AND ef.origin = 'auto'",
                (list(entity_ids), list(function_ids)),
            )
        for offset in range(0, len(to_upsert), ENTITY_FUNCTION_BATCH_SIZE):
            batch = to_upsert[offset : offset + ENTITY_FUNCTION_BATCH_SIZE]
            entity_ids, function_ids, weights = zip(*batch, strict=True)
            conn.execute(
                "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
                "SELECT v.entity_id, v.function_id, v.weight, 'auto' "
                "FROM unnest(%s::uuid[], %s::uuid[], %s::real[]) AS v(entity_id, function_id, weight) "
                "JOIN cmap.entity e ON e.id = v.entity_id "
                "FOR KEY SHARE OF e "
                "ON CONFLICT (entity_id, function_id) DO UPDATE "
                "SET weight = EXCLUDED.weight WHERE cmap.entity_function.origin = 'auto'",
                (list(entity_ids), list(function_ids), list(weights)),
            )
    return int(
        conn.execute(
            "SELECT count(DISTINCT entity_id) FROM cmap.entity_function"
        ).fetchone()[0]
    )


def backfill_eval_functions(conn: Any) -> int:
    """Pre-fill ``cmap.eval_question.function`` from the B1 question metadata.

    Idempotent: only rows whose ``function`` is still NULL are filled, so an
    admin's later edit on the eval page is never clobbered. A question naming
    exactly one active department also gets its ``function_id`` (#2104).
    """
    if not B1_SEED_PATH.exists():
        return 0
    data = json.loads(B1_SEED_PATH.read_text(encoding="utf-8"))
    filled = 0
    for item in data.get("questions") or []:
        names = [
            str(name).strip()
            for name in item.get("functions") or []
            if str(name).strip()
        ]
        question = str(item.get("question") or "")
        if not names or not question:
            continue
        row = conn.execute(
            "UPDATE cmap.eval_question SET function = %s "
            "WHERE question = %s AND function IS NULL RETURNING id",
            (names, question),
        ).fetchone()
        if row is not None:
            filled += 1
    # The array holds keys or display names.
    conn.execute(
        "UPDATE cmap.eval_question q SET function_id = f.id FROM cmap.function f "
        "WHERE f.active AND q.function_id IS NULL AND cardinality(q.function) = 1 "
        "AND (f.key = q.function[1] OR lower(f.name) = lower(q.function[1]))"
    )
    return filled


def _classify_and_write(
    item: dict[str, Any],
    functions: list[dict[str, Any]],
    known: dict[str, str],
    prompt_hash: str,
    cfg: Settings,
) -> bool:
    """Classify one chunk without holding a database connection over the model call.

    Holding a pooled connection (idle in transaction) while waiting on the
    model starved the shared pool and stalled relations workers (#768).
    """
    pool = get_pool()
    with pool.connection() as conn:
        priors = _hint_prior(conn, item["department_hint"])
        priors.update(_speaker_priors(conn, item["speaker"]))
        conn.commit()
    donor: reuse.Donor | None = item.get("donor")
    reply: dict[str, Any] = {}
    if donor is None:
        weights, used_model = _classify_chunk_with_model(
            item["text"],
            functions,
            priors,
            cfg,
            origin=item.get("origin"),
            reply=reply,
            now=item.get("now") or "",
        )
    else:
        weights = merge_priors(_evidence(donor.answer, known, cfg), priors)
        used_model, reply = donor.model, donor.reply()
    payload = {
        "functions": [{"key": key, "weight": w} for key, w in weights.items()],
        **reply,
    }
    try:
        with pool.connection() as conn:
            written = _write_chunk_functions(
                conn,
                item["chunk_id"],
                weights,
                known,
                prompt_hash,
                used_model,
                payload,
            )
            if donor is not None and written:
                reuse.confirm(
                    conn, "function", prompt_hash, item["chunk_id"], donor,
                    lambda d: set(_evidence(d.answer, known, cfg)),
                )
            conn.commit()
    except reuse.DonorGoneError:
        item["donor"] = None  # also for the caller's count
        with pool.connection() as conn:
            item["text"] = reuse.words_now(conn, item["chunk_id"])
        return _classify_and_write(item, functions, known, prompt_hash, cfg)
    return written


def sort_passage(chunk_id: str, functions: list[dict[str, Any]], cfg: Settings) -> None:
    """Sort one passage before it is read, with the request job ``function_assign`` sends.

    Its own request: asked together with the passage kind, both answers changed
    (#3115). Whatever fails here is left to the job, never to the reading.
    """
    if not functions or not decisions_available(cfg):
        return
    try:
        prompt_hash = function_assign_prompt_hash()
        with get_pool().connection() as conn:
            rows = conn.execute(
                "SELECT c.id::text, c.text, c.locator, s.department_hint, s.origin, "
                "c.source_id::text FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
                "WHERE c.id = %s AND NOT EXISTS (SELECT 1 FROM cmap.extraction e "
                "  WHERE e.chunk_id = c.id AND e.stage = 'function' AND e.prompt_hash = %s)",
                (chunk_id, prompt_hash),
            ).fetchall()
            items = _with_speakers(conn, rows)
        known = {item["key"]: item["id"] for item in functions}
        for item in items:
            _classify_and_write(item, functions, known, prompt_hash, cfg)
    except Exception as exc:  # noqa: BLE001 - the job sorts it later
        logger.warning("passage %s not sorted before its reading: %s", chunk_id, exc)


def entity_counts(conn: Any) -> dict[str, dict[str, int]]:
    """Names per function, with its processes and people. Reads two whole tables."""
    return {
        str(row[0]): {"entities": row[1], "processes": row[2], "people": row[3]}
        for row in conn.execute(
            "SELECT ef.function_id::text, count(*), "
            "count(*) FILTER (WHERE e.entity_type = 'Process'), "
            "count(*) FILTER (WHERE e.entity_type IN ('Person', 'Role')) "
            "FROM cmap.entity_function ef JOIN cmap.entity e ON e.id = ef.entity_id "
            "GROUP BY 1"
        ).fetchall()
    }


def _store_entity_counts(conn: Any) -> None:
    """Keep the counts for the map page, which would take ten seconds (#1920)."""
    # Lock before counting so a concurrent admin invalidation cannot be overwritten.
    functions = conn.execute(
        "SELECT id::text FROM cmap.function ORDER BY id FOR NO KEY UPDATE"
    ).fetchall()
    counts = entity_counts(conn)
    for (function_id,) in functions:
        conn.execute(
            "UPDATE cmap.function SET entity_counts = %s WHERE id = %s",
            (Json(counts.get(function_id, {})), function_id),
        )


def _new_york_now() -> datetime:
    return datetime.now(ZoneInfo("America/New_York"))


def queue_weekly_recount(conn: Any) -> bool:
    """Queue this week's full recount once, in the night to Saturday, New York time.

    It puts right what the narrow recount can miss (sql/190). It is an ordinary
    ``function_assign`` job: the one whole-map worker runs it, so it never runs
    beside a report build.
    """
    now = _new_york_now()
    if now.isoweekday() != 6 or now.hour not in range(1, 6):
        return False
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('function_recount'))")
    row = conn.execute(
        "INSERT INTO cmap.job (kind, payload) "
        "SELECT 'function_assign', '{\"full\": true}'::jsonb "
        "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'function_assign' "
        "AND payload @> '{\"full\": true}' "
        "AND created_at > now() - interval '12 hours') RETURNING id"
    ).fetchone()
    conn.commit()
    return row is not None


def run_function_assign(
    settings: Settings | None = None, *, full: bool = False
) -> dict[str, int]:
    """Classify pending chunks, roll up source/entity rows, backfill eval.

    The roll-up recounts what changed since the last one; ``full`` recounts
    everything.
    """
    cfg = settings if settings is not None else get_settings()
    with get_pool().connection() as conn:
        functions = load_functions(conn)
        if not functions:
            raise FunctionAssignError(
                "no active functions in cmap.function; load the C1 vocabulary first"
            )
        known = {item["key"]: item["id"] for item in functions}
        prompt_hash = function_assign_prompt_hash()
        if full:
            # Noted like any change, so it survives a backlog or a failed run.
            conn.execute(
                "INSERT INTO cmap.rollup_change (kind) VALUES ('source'), ('entity')"
            )
        pending = _with_donors(
            conn, _pending_chunks(conn, prompt_hash), functions, prompt_hash, cfg
        )
        conn.commit()

    default_model = stage_model(cfg, "flat") or message_function_model(cfg)
    if default_model is None and not decisions_available(cfg):
        raise FunctionAssignError(
            "no model on the flat seat or decision model (BRAIN_DECISION_MODEL / BRAIN_FLAT_MODEL / BRAIN_FRONTIER_MODEL)"
        )
    classified = skipped = 0
    for item in pending:
        if _classify_and_write(item, functions, known, prompt_hash, cfg):
            classified += 1
        else:
            skipped += 1

    more = len(pending) >= PENDING_BATCH
    with get_pool().connection() as conn:
        if more:
            # Mid-backlog: roll up only the touched sources and queue the next
            # batch; the full roll-up runs once the backlog is empty.
            touched = sorted({item["source_id"] for item in pending})
            sources = _aggregate_sources_subset(conn, touched, known)
            entities = 0
            eval_filled = 0
            insert_job(conn, "function_assign", {"refresh_communities": True})
            if conn.execute(
                "SELECT 1 FROM cmap.function WHERE active AND entity_counts IS NULL LIMIT 1"
            ).fetchone():
                _store_entity_counts(conn)
        else:
            sources = _roll_up_sources(conn, known)
            conn.commit()
            entities = _roll_up_entities(conn)
            _store_entity_counts(conn)
            conn.commit()
            eval_filled = backfill_eval_functions(conn)
            conn.commit()
        conn.commit()
    stats = {
        "classified": classified,
        "skipped": skipped,
        "sources": sources,
        "entities": entities,
        "eval_filled": eval_filled,
        "more": int(more),
    }
    if reused := sum(item["donor"] is not None for item in pending):
        stats["reused"] = reused
    logger.info("function_assign %s", stats)
    return stats


@contextmanager
def _own_writes(conn: Any) -> Iterator[None]:
    """Keep a roll-up's own rows out of ``cmap.rollup_change`` (sql/190).

    No ``finally``: a failed statement aborts the transaction, which ends the
    setting, and resetting it there would replace the real error.
    """
    conn.execute("SELECT set_config('brain.rollup', 'on', true)")
    yield
    conn.execute("SELECT set_config('brain.rollup', '', true)")


def _claim_changes(conn: Any, kinds: tuple[str, ...]) -> list[Any]:
    """Take the noted changes of these kinds, in the roll-up's own transaction.

    A failed roll-up puts them back. A change committed after this statement
    stays for the next run.
    """
    if conn.execute(
        "SELECT count(*) > %s FROM cmap.rollup_change WHERE kind = ANY(%s)",
        (FULL_ABOVE_CHANGES, list(kinds)),
    ).fetchone()[0]:
        conn.execute("DELETE FROM cmap.rollup_change WHERE kind = ANY(%s)", (list(kinds),))
        return [(kinds[0], None, None, None, None)]
    return conn.execute(
        "WITH gone AS (DELETE FROM cmap.rollup_change WHERE kind = ANY(%s) "
        "RETURNING kind, target, chunk_id, function_id, weight) "
        "SELECT kind, target::text, chunk_id::text, function_id::text, max(weight) "
        "FROM gone GROUP BY kind, target, chunk_id, function_id",
        (list(kinds),),
    ).fetchall()


def _roll_up_sources(conn: Any, known: dict[str, str]) -> int:
    """Recount the sources that changed; all of them when a row says so."""
    changes = _claim_changes(conn, ("source",))
    if any(row[1] is None and row[2] is None for row in changes):
        return _aggregate_sources(conn, known)
    targets = {row[1] for row in changes if row[1] is not None}
    chunks = sorted({row[2] for row in changes if row[1] is None})
    for start in range(0, len(chunks), ENTITY_FUNCTION_BATCH_SIZE):
        # A chunk removed since then was noted with its source (sql/190).
        targets.update(
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT source_id::text FROM cmap.chunk WHERE id = ANY(%s::uuid[])",
                (chunks[start : start + ENTITY_FUNCTION_BATCH_SIZE],),
            ).fetchall()
        )
    ids = sorted(targets)
    return sum(
        _aggregate_sources_subset(conn, ids[start : start + ENTITY_FUNCTION_BATCH_SIZE], known)
        for start in range(0, len(ids), ENTITY_FUNCTION_BATCH_SIZE)
    )


def _roll_up_entities(conn: Any) -> int:
    """Recount the names that changed; all of them when a row says so.

    A name's weight for a department is the highest one among its mentions. New
    evidence can only raise it, so only the new chunks are read. Removed
    evidence matters only if it was as strong as the stored weight and no other
    mention is as strong; only then is that department read again.
    """
    changes = _claim_changes(conn, ("entity", "entity_added", "entity_lost"))
    if any(kind == "entity" and target is None and chunk is None
           for kind, target, chunk, _, _ in changes):
        return _aggregate_entities(conn)
    redo = sorted({target for kind, target, _, _, _ in changes if kind == "entity"})
    seen = set(redo)
    linked: dict[str, list[str]] = {}
    chunks = sorted({chunk for _, target, chunk, _, _ in changes if target is None})
    for start in range(0, len(chunks), ENTITY_FUNCTION_BATCH_SIZE):
        # A mention removed since then was noted with its name (sql/190).
        for chunk, target in conn.execute(
            "SELECT DISTINCT chunk_id::text, entity_id::text FROM cmap.mention "
            "WHERE chunk_id = ANY(%s::uuid[]) AND entity_id IS NOT NULL",
            (chunks[start : start + ENTITY_FUNCTION_BATCH_SIZE],),
        ).fetchall():
            linked.setdefault(chunk, []).append(target)
    added: set[tuple[str, str]] = set()
    lost: dict[tuple[str, str], float] = {}
    for kind, target, chunk, function_id, weight in changes:
        for name in [target] if target is not None else linked.get(chunk, []):
            if name in seen:
                continue
            if kind == "entity_added":
                added.add((name, chunk))
            elif kind == "entity_lost":
                lost[(name, function_id)] = max(weight, lost.get((name, function_id), 0.0))
    with _own_writes(conn):
        _recount_names(conn, redo)
        _recount_lost(conn, sorted(lost.items()))
        _add_evidence(conn, sorted(added))
    return len(seen | {name for name, _ in added} | {name for name, _ in lost})


def _recount_names(conn: Any, names: list[str]) -> None:
    """Every auto row of these names again, from all their mentions."""
    for start in range(0, len(names), ENTITY_FUNCTION_BATCH_SIZE):
        ids = names[start : start + ENTITY_FUNCTION_BATCH_SIZE]
        # Losing a weak mention must not rewrite still-supported assignments.
        conn.execute(
            "WITH desired AS MATERIALIZED ("
            "  SELECT m.entity_id, cf.function_id, max(cf.weight) AS weight "
            "  FROM cmap.mention m "
            "  JOIN cmap.chunk_function cf ON cf.chunk_id = m.chunk_id "
            "  JOIN cmap.entity e ON e.id = m.entity_id "
            "  WHERE m.entity_id = ANY(%s::uuid[]) "
            "  GROUP BY m.entity_id, cf.function_id"
            "), removed AS ("
            "  DELETE FROM cmap.entity_function ef "
            "  WHERE ef.origin = 'auto' AND ef.entity_id = ANY(%s::uuid[]) "
            "  AND NOT EXISTS (SELECT 1 FROM desired d "
            "    WHERE d.entity_id = ef.entity_id AND d.function_id = ef.function_id)"
            ") INSERT INTO cmap.entity_function AS held (entity_id, function_id, weight, origin) "
            "SELECT entity_id, function_id, weight, 'auto' FROM desired "
            "ON CONFLICT (entity_id, function_id) DO UPDATE SET weight = excluded.weight "
            "WHERE held.origin = 'auto' AND held.weight IS DISTINCT FROM excluded.weight",
            (ids, ids),
        )


def _recount_lost(conn: Any, lost: list[tuple[tuple[str, str], float]]) -> None:
    """Read a name's department again only if its stored weight lost its support."""
    for start in range(0, len(lost), ENTITY_FUNCTION_BATCH_SIZE):
        batch = lost[start : start + ENTITY_FUNCTION_BATCH_SIZE]
        # OFFSET 0 keeps the look-up one probe per row that stops at the first hit.
        gone = conn.execute(
            "SELECT ef.entity_id::text, ef.function_id::text "
            "FROM unnest(%s::uuid[], %s::uuid[], %s::real[]) "
            "  AS v(entity_id, function_id, weight) "
            "JOIN cmap.entity_function ef "
            "  ON ef.entity_id = v.entity_id AND ef.function_id = v.function_id "
            "WHERE ef.origin = 'auto' AND ef.weight <= v.weight AND NOT EXISTS ("
            "  SELECT 1 FROM cmap.mention m JOIN cmap.chunk_function cf "
            "    ON cf.chunk_id = m.chunk_id AND cf.function_id = ef.function_id "
            "  WHERE m.entity_id = ef.entity_id AND cf.weight >= ef.weight OFFSET 0)",
            (
                [name for (name, _), _ in batch],
                [function_id for (_, function_id), _ in batch],
                [weight for _, weight in batch],
            ),
        ).fetchall()
        if not gone:
            continue
        names, functions = zip(*gone, strict=True)
        conn.execute(
            "DELETE FROM cmap.entity_function ef USING "
            "unnest(%s::uuid[], %s::uuid[]) AS v(entity_id, function_id) "
            "WHERE ef.entity_id = v.entity_id AND ef.function_id = v.function_id "
            "AND ef.origin = 'auto'",
            (list(names), list(functions)),
        )
        conn.execute(
            "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
            "SELECT m.entity_id, cf.function_id, max(cf.weight), 'auto' "
            "FROM unnest(%s::uuid[], %s::uuid[]) AS v(entity_id, function_id) "
            "JOIN cmap.mention m ON m.entity_id = v.entity_id "
            "JOIN cmap.chunk_function cf "
            "  ON cf.chunk_id = m.chunk_id AND cf.function_id = v.function_id "
            "JOIN cmap.entity e ON e.id = m.entity_id "
            "GROUP BY m.entity_id, cf.function_id "
            "ON CONFLICT (entity_id, function_id) DO NOTHING",
            (list(names), list(functions)),
        )


def _add_evidence(conn: Any, added: list[tuple[str, str]]) -> None:
    """Raise names' weights with the departments of these (name, chunk) pairs."""
    for start in range(0, len(added), ENTITY_FUNCTION_BATCH_SIZE):
        names, chunks = zip(*added[start : start + ENTITY_FUNCTION_BATCH_SIZE], strict=True)
        conn.execute(
            "INSERT INTO cmap.entity_function AS held "
            "(entity_id, function_id, weight, origin) "
            "SELECT m.entity_id, cf.function_id, max(cf.weight), 'auto' "
            "FROM unnest(%s::uuid[], %s::uuid[]) AS v(entity_id, chunk_id) "
            "JOIN cmap.mention m "
            "  ON m.entity_id = v.entity_id AND m.chunk_id = v.chunk_id "
            "JOIN cmap.chunk_function cf ON cf.chunk_id = m.chunk_id "
            "JOIN cmap.entity e ON e.id = m.entity_id "
            "GROUP BY m.entity_id, cf.function_id "
            "ON CONFLICT (entity_id, function_id) DO UPDATE "
            "SET weight = EXCLUDED.weight "
            "WHERE held.origin = 'auto' AND held.weight < EXCLUDED.weight",
            (list(names), list(chunks)),
        )


def _aggregate_sources_subset(
    conn: Any, source_ids: list[str], known: dict[str, str]
) -> int:
    """Recompute auto ``cmap.source_function`` rows for ``source_ids`` only."""
    # Row locks before the table lock: a deleted source drops out here and the
    # rest cannot be deleted until commit.
    source_ids = [
        row[0]
        for row in conn.execute(
            "SELECT id::text FROM cmap.source WHERE id = ANY(%s::uuid[]) "
            "ORDER BY id FOR KEY SHARE",
            (source_ids,),
        ).fetchall()
    ]
    if not source_ids:
        return 0
    with _own_writes(conn):
        conn.execute("LOCK TABLE cmap.source_function IN SHARE ROW EXCLUSIVE MODE")
        conn.execute(
            "DELETE FROM cmap.source_function WHERE origin = 'auto' AND source_id = ANY(%s::uuid[])",
            (source_ids,),
        )
        conn.execute(
            "INSERT INTO cmap.source_function (source_id, function_id, weight, origin) "
            "SELECT ch.source_id, cf.function_id, max(cf.weight), 'auto' "
            "FROM cmap.chunk_function cf JOIN cmap.chunk ch ON ch.id = cf.chunk_id "
            "WHERE ch.source_id = ANY(%s::uuid[]) "
            "GROUP BY ch.source_id, cf.function_id "
            "ON CONFLICT (source_id, function_id) DO NOTHING",
            (source_ids,),
        )
        empty = conn.execute(
            "SELECT s.id::text FROM cmap.source s "
            "WHERE s.id = ANY(%s::uuid[]) AND NOT EXISTS "
            "(SELECT 1 FROM cmap.source_function sf WHERE sf.source_id = s.id)",
            (source_ids,),
        ).fetchall()
        fallback_id = known.get(FALLBACK_FUNCTION_KEY)
        for (source_id,) in empty:
            if fallback_id is None:
                logger.warning(
                    "source %s carried no function and %s is not in the vocabulary",
                    source_id,
                    FALLBACK_FUNCTION_KEY,
                )
                continue
            conn.execute(
                "INSERT INTO cmap.source_function (source_id, function_id, weight, origin) "
                "VALUES (%s, %s, %s, 'auto') "
                "ON CONFLICT (source_id, function_id) DO NOTHING",
                (source_id, fallback_id, FALLBACK_WEIGHT),
            )
            logger.warning(
                "source %s carried no function; assigned %s at weight %.2f",
                source_id,
                FALLBACK_FUNCTION_KEY,
                FALLBACK_WEIGHT,
            )
    covered = conn.execute(
        "SELECT count(DISTINCT source_id) FROM cmap.source_function WHERE source_id = ANY(%s::uuid[])",
        (source_ids,),
    ).fetchone()[0]
    return int(covered)


def assign_sources_functions(
    source_ids: list[str], settings: Settings | None = None
) -> dict[str, int]:
    """Classify pending chunks and roll up ``cmap.source_function`` for ``source_ids`` only."""
    cleaned_ids: list[str] = []
    seen: set[str] = set()
    for raw_id in source_ids:
        sid = str(raw_id or "").strip()
        if sid and sid not in seen:
            seen.add(sid)
            cleaned_ids.append(sid)
    if not cleaned_ids:
        return {"classified": 0, "sources": 0}

    cfg = settings if settings is not None else get_settings()
    pool = get_pool(cfg)
    with pool.connection() as conn:
        functions = load_functions(conn)
        if not functions:
            return {"classified": 0, "sources": 0}
        default_model = stage_model(cfg, "flat") or message_function_model(cfg)
        if default_model is None and not decisions_available(cfg):
            return {"classified": 0, "sources": 0}
        known = {item["key"]: item["id"] for item in functions}
        prompt_hash = function_assign_prompt_hash()
        pending = _with_donors(
            conn,
            _pending_chunks_for_sources(conn, prompt_hash, cleaned_ids),
            functions,
            prompt_hash,
            cfg,
        )
        conn.commit()

    done = classified = 0
    sources = 0
    try:
        for item in pending:
            classified += _classify_and_write(item, functions, known, prompt_hash, cfg)
            done += 1
    finally:
        # A failure part way must not leave finished sources without their
        # roll-up: a retry sees no unclassified chunk and skips them (#1117).
        unfinished = {item["source_id"] for item in pending[done:]}
        finished = [sid for sid in cleaned_ids if sid not in unfinished]
        with pool.connection() as conn:
            sources = _aggregate_sources_subset(conn, finished, known)
            conn.commit()
    stats = {"classified": classified, "sources": sources}
    if reused := sum(item["donor"] is not None for item in pending[:done]):
        stats["reused"] = reused
    if done > classified:
        stats["skipped"] = done - classified
    logger.info("assign_sources_functions %s", stats)
    return stats


def handle_function_assign(job: dict[str, Any]) -> None:
    """Job ``function_assign``: classify chunks and roll up the assignments."""
    stats = run_function_assign(full=bool((job.get("payload") or {}).get("full")))
    job_id = job.get("id")
    if job_id is not None:
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = jsonb_set(payload, '{stats}', %s::jsonb) WHERE id = %s",
                (Json(stats), job_id),
            )
            conn.commit()
    logger.info("function_assign job=%s stats=%s", job_id, stats)
