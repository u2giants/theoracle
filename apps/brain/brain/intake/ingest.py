"""Kept thread becomes a source (plan_pm_message_intake.md step 1.6, issue #607).

Run: ``python -m brain.intake.ingest [--origin email] [--limit N] [--thread-prefix PREFIX]`` or the
``intake_ingest`` job. Each cleaned, pending thread is rendered as the JSON
turn list the transcript reader accepts (``speaker``, ``text``, ``timestamp``)
and stored as a ``transcript`` source with ``origin`` and ``external_ref``
set and its date taken from the first record (no date model call). The
reader packs its messages into full passages (``read_message_thread``).

A thread that gained messages since it was ingested becomes a NEW source
that supersedes the old one (``cmap.source_version``, origin
``intake_update``); an unchanged thread is skipped.

Spend: refuses to run without BRAIN_INTAKE_MAX_USD. That cap is the whole
run's AI spend: sorting (the gate) is charged first, and ingest stops queueing
once sorting plus the estimated downstream cost reaches it (#768 task 5).
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import logging
import time
import uuid
from collections import deque
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfo

from psycopg.errors import DeadlockDetected
from psycopg.types.json import Json

from brain import storage as storage_mod
from brain.config import Settings, get_settings, intake_spend_cap, openai_api_key
from brain.db import get_pool, insert_job
from brain.intake.clean import _REPLY_PREFIX, _SECRET, thread_evidence
from brain.intake.gate import gate_pending_threads, without_erased_quotes
from brain.intake.passwords import (
    PASSWORD_REMOVED,
    Removed,
    older_copy,
    strip_passwords,
)
from brain.intake.private_talk import KIND as PRIVATE_CHECK_KIND
from brain.intake.private_talk import ORIGINS as PRIVATE_TALK_ORIGINS
from brain.intake.private_talk import (
    Cut,
    _lines,
    applies,
    drop_private,
    money_stop,
    split_title,
    with_title,
)
from brain.intake.retract import (
    _exists,
    _graph_entities_exist,
    lock_intake_source_changes,
    retract_or_delete_source_data,
    thread_source_ids,
)
from brain.intake.screen import REMOVED_MARKER, contains_secret, safe_title
from brain.intake.spend import RunBudget
from brain.llm import is_billing_refusal
from brain.llm_batch import is_openai_batch_model
from brain.read.chunk import WINDOW_TOKENS, count_tokens
from brain.read.fill_messages import messages_in, store_messages
from brain.seats import message_relations_chosen, stage_model
from brain.versions import settle_replaced
from brain.visibility import (
    PRIVATE_PAPER,
    _set_visibility,
    enforce_map_eligibility,
    normalize_visibility,
)

logger = logging.getLogger(__name__)

EASTERN = ZoneInfo("America/New_York")
# Upper bound per passage for flat + relations + function_assign (#607). Rounded
# up so BRAIN_INTAKE_MAX_USD trips early rather than late.
EST_USD_PER_PASSAGE = 0.001
EST_USD_PER_PASSAGE_BATCH_3PASS = 0.0018
EST_USD_PER_PASSAGE_SYNC_3PASS = 0.0032
EST_USD_PER_PASSAGE_RAG_ONLY = 0.0002
INTAKE_SWEEP_SECONDS = 3600
# A general run stops here and the next one carries on: whole walks took 2 to 5
# hours, started over at every release and kept other jobs waiting (#2030).
GENERAL_RUN_SECONDS = 1200.0
# Sorting comes before that clock, so a general run also sorts fewer threads.
GENERAL_RUN_GATE_THREADS = 500
MAX_RECHECK_ATTEMPTS = 2
# A date in the future holds a conversation: no walk takes it or changes that date.
_MARK_INGESTED = (
    "UPDATE cmap.intake_thread SET ingested_at = now() "
    "WHERE origin = %s AND thread_key = %s AND ingested_at <= now()"
)
_recent_cost_logs: deque[dict[str, str | float]] = deque(maxlen=100)
_cost_logs_lock = Lock()


def recent_intake_cost_logs() -> list[dict[str, str | float]]:
    """Return only the approved fields from this process's hourly intake log events."""
    with _cost_logs_lock:
        return list(_recent_cost_logs)


def estimated_usd_per_passage(settings: Settings) -> float:
    """Conservative per-passage dollar ceiling for the active message route."""
    if not message_relations_chosen(settings):
        return EST_USD_PER_PASSAGE
    if (
        settings.brain_relations_batch_enabled
        and openai_api_key(settings)
        and is_openai_batch_model(stage_model(settings, "relations_messages"))
    ):
        return EST_USD_PER_PASSAGE_BATCH_3PASS
    return EST_USD_PER_PASSAGE_SYNC_3PASS


def estimated_usd_per_thread_passage(settings: Settings, tier: str | None) -> float:
    """Per-passage estimate accounting for RAG-only vs full extraction tiers."""
    if tier == "transactional_routine":
        return EST_USD_PER_PASSAGE_RAG_ONLY
    return estimated_usd_per_passage(settings)


def speaker_of(origin: str, author_ref: str | None, raw: dict[str, Any]) -> str:
    """Display name of a message's author, from the record itself."""
    name: Any = None
    if origin == "teams_chat":
        name = ((raw.get("from") or {}).get("user") or {}).get("displayName")
    elif origin == "email":
        name = ((raw.get("from") or {}).get("emailAddress") or {}).get("name")
    elif origin == "clickup":
        if author_ref == "ClickUp":
            return "ClickUp"
        name = (raw.get("user") or {}).get("username") or (
            raw.get("creator") or {}
        ).get("username")
    name = " ".join(str(name or "").split())
    return name or "Unknown"


def safe_time(
    sent_at: datetime | None, collected_at: datetime, now: datetime
) -> datetime:
    """A record's time: its own, else when it was collected; never in the future."""
    t = sent_at or collected_at
    return min(t, now)


def file_note(files: dict[str, Any] | None) -> str | None:
    """B3: say which files the message carried, so a gap is never silent."""
    if not files:
        return None
    read, gaps = int(files.get("read") or 0), [g for g in files.get("gaps") or [] if g]
    if not read and not gaps:
        return None
    parts = [f"{read} attached file(s) read separately"] if read else []
    if gaps:
        parts.append("some attached files could not be read (" + ", ".join(sorted(gaps)) + ")")
    return "[" + "; ".join(parts) + "]"


def _turns(rows: list[dict[str, Any]], origin: str, now: datetime) -> list[dict[str, Any]]:
    """JSON turn list; a secret-dropped message stays as a marker turn."""
    turns = []
    # A legacy message hidden from the source cannot stand in for a quote.
    rows = [
        {**r, "drop_reason": "secret"}
        if r["drop_reason"] != "secret" and contains_secret(r["body_text"], r["raw"])
        else r
        for r in rows
    ]
    evidence = thread_evidence(rows) if origin == "email" else [(None, None)] * len(rows)
    for r, (clean_text, derived) in zip(rows, evidence, strict=True):
        when = safe_time(r["sent_at"], r["collected_at"], now)
        secret = r["drop_reason"] == "secret"
        text = REMOVED_MARKER if secret else (clean_text or r["body_text"])
        note = None if secret else file_note(r.get("files"))
        if note:
            text = f"{text}\n{note}" if text else note
        speaker = speaker_of(origin, r["author_ref"], r["raw"] or {})
        if contains_secret(speaker, None):
            speaker = "Unknown"
        turns.append(
            {
                "speaker": speaker,
                "text": text,
                "timestamp": when.astimezone(UTC).isoformat(),
                # Suppressed quotes also need their source hash and removal reason.
                **(
                    {"derived": derived}
                    if derived and not secret and (derived["spans"] or "gap" in derived)
                    else {}
                ),
            }
        )
    return turns


# SQL prefilter mirroring clean._SECRET; line breaks are unescaped first so a
# credential at the start of a line inside a raw field is not hidden.
_LEGACY_SECRET_SQL = (
    r"(-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}"
    r"|(sk|rk|pk)[-_](live|test|proj|or)?[-_]?[A-Za-z0-9_-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}|xox[abpr]-[A-Za-z0-9-]{10,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|(password|passwd|pwd|passcode|api[ _-]?key|secret|token)\s*[:=]\s*\S{4,})"
)


CREDENTIAL_REMOVED = "[credential removed]"


def _redact(value: Any) -> Any:
    """Replace credential matches in every string leaf (line breaks unescaped)."""
    if isinstance(value, str):
        return _SECRET.sub(CREDENTIAL_REMOVED, value)
    if isinstance(value, dict):
        return {k: _redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def _redact_text(text: str) -> str:
    """Redact a chunk, also where a JSON-escaped line break hides a credential.

    Pieces between literal backslash-n sequences are redacted separately and
    rejoined, so no other byte of the chunk changes.
    """
    return "\\n".join(_SECRET.sub(CREDENTIAL_REMOVED, p) for p in text.split("\\n"))


def screen_legacy_rows(conn: Any, page: int = 5000, storage: Any = None) -> int:
    """B2 (#768): contain credentials stored before pre-storage screening.

    Order is restart-safe (each step is found again until the last commits):
    1. stored thread files of every source version built from an affected
       thread or holding an affected chunk are redacted in place;
    2. chunk text and extraction payloads have each credential replaced;
    3. the intake row becomes ``drop_reason='secret'`` with text and raw blanked.
    Reads in pages and blanks at most one page of intake rows per run.
    A thread file that cannot be read or cleaned stops the run before step 2:
    the rows are the only pointer to it. Only a file that is gone is skipped.
    Returns blanked intake rows.
    """
    hits = []
    after_id = None
    while len(hits) < page:
        # Use the collector's full screen, including structured credentials.
        # Advance past clean rows so they cannot consume the erasure limit.
        rows = conn.execute(
            "SELECT id, origin, thread_key, body_text, raw FROM cmap.intake_item "
            + ("WHERE id > %s " if after_id is not None else "")
            + "ORDER BY id LIMIT %s",
            (after_id, page) if after_id is not None else (page,),
        ).fetchall()
        hits.extend([r for r in rows if contains_secret(r[3], r[4])][: page - len(hits)])
        if len(rows) < page:
            break
        after_id = rows[-1][0]
    chunks = [
        (cid, sid, text)
        for cid, sid, text in conn.execute(
            "SELECT id, source_id::text, text FROM cmap.chunk "
            "WHERE replace(text, '\\n', ' ') ~* %s LIMIT %s",
            (_LEGACY_SECRET_SQL, page),
        ).fetchall()
        if _redact_text(text) != text
    ]
    extractions = [
        (eid, payload)
        for eid, payload in conn.execute(
            "SELECT id, payload FROM cmap.extraction "
            "WHERE replace(payload::text, '\\n', ' ') ~* %s LIMIT %s",
            (_LEGACY_SECRET_SQL, page),
        ).fetchall()
        if _redact(payload) != payload
    ]
    if not (hits or chunks or extractions):
        return 0
    sources = {sid for _, sid, _ in chunks}
    for _, origin, key, _, _ in hits:
        sources.update(thread_source_ids(conn, origin, key))
    paths = conn.execute(
        "SELECT id::text, storage_path FROM cmap.source WHERE id = ANY(%s::uuid[]) "
        "AND storage_path LIKE 'cmap/%%/thread.json'",
        (sorted(sources),),
    ).fetchall()
    store = storage or storage_mod.get_storage()
    for source_id, path in paths:
        try:
            stored = store.download(path)
        except storage_mod.StorageError as exc:
            if exc.status == 404:
                continue  # a missing file holds nothing to redact
            raise
        try:
            turns = json.loads(stored)
        except ValueError:
            # The decode error holds the file's text; name the source only.
            raise ValueError(f"stored thread file of source {source_id} is not valid JSON") from None
        clean = _redact(turns)
        if clean != turns:
            store.upload(
                path,
                json.dumps(clean, ensure_ascii=False, indent=0).encode("utf-8"),
                "application/json",
            )
    for cid, _, text in chunks:
        conn.execute(
            "UPDATE cmap.chunk SET text = %s WHERE id = %s",
            (_redact_text(text), cid),
        )
    # Written again by the next fill; today's careful rule until then (#3159).
    conn.execute(
        "DELETE FROM cmap.conversation_messages WHERE source_id = ANY(%s::uuid[])",
        (sorted(sources),),
    )
    for eid, payload in extractions:
        conn.execute(
            "UPDATE cmap.extraction SET payload = %s WHERE id = %s",
            (Json(_redact(payload)), eid),
        )
    ids = [r[0] for r in hits]
    if ids:
        from brain.resolve.parties import forget_samples  # noqa: PLC0415

        forget_samples(conn, ids)  # before raw is blanked
        conn.execute(
            "UPDATE cmap.intake_item SET drop_reason = 'secret', body_text = '', "
            "raw = '{}'::jsonb, content_hash = encode(sha256(''::bytea), 'hex') "
            "WHERE id = ANY(%s)",
            (ids,),
        )
    conn.commit()
    return len(ids)


def estimate_passages(text_tokens: int) -> int:
    return max(1, -(-text_tokens // WINDOW_TOKENS))


def _threads(
    conn: Any,
    origin: str | None,
    limit: int | None,
    prefix: str | None = None,
    since: datetime | None = None,
) -> list[tuple]:
    sql = (
        "SELECT origin, thread_key, title, tier FROM cmap.intake_thread "
        "WHERE verdict = 'kept' AND ingested_at <= now() "
        + ("AND origin = %(o)s " if origin else "")
        + ("AND starts_with(thread_key, %(prefix)s) " if prefix is not None else "")
        + (
            "AND COALESCE(ended_at, started_at, updated_at) >= %(since)s "
            if since is not None
            else ""
        )
        # Never-ingested threads first (#768), then changed ones, then the one
        # checked longest ago, so a run that stops early is resumed (#2030). A new
        # thread already tried without success waits with the last group.
        + "ORDER BY (source_id IS NULL AND updated_at >= ingested_at) DESC, "
        "(updated_at > ingested_at) DESC, "
        "ingested_at, ended_at DESC NULLS LAST, thread_key"
        + (" LIMIT %(n)s" if limit else "")
    )
    return conn.execute(
        sql, {"o": origin, "n": limit, "prefix": prefix, "since": since}
    ).fetchall()


def _held(conn: Any, origin: str, key: str) -> bool:
    """Whether the conversation was put on hold after the walk made its list."""
    return bool(
        conn.execute(
            "SELECT EXISTS (SELECT 1 FROM cmap.intake_thread "
            "WHERE origin = %s AND thread_key = %s AND ingested_at > clock_timestamp())",
            (origin, key),
        ).fetchone()[0]
    )


def _items(conn: Any, origin: str, key: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, author_ref, sent_at, body_text, raw, drop_reason, collected_at, "
        # B3: files on the message: how many are readable, which could not be.
        "(SELECT jsonb_build_object('read', count(*) FILTER (WHERE f.status = 'ready'), "
        "'gaps', COALESCE(jsonb_agg(DISTINCT f.gap_reason) FILTER (WHERE f.status = 'gap'), "
        "'[]'::jsonb)) FROM cmap.message_file f WHERE f.origin = intake_item.origin "
        "AND f.message_ref = intake_item.external_id AND f.status <> 'withdrawn') "
        "FROM cmap.intake_item WHERE origin = %s AND thread_key = %s "
        "AND (drop_reason IS NULL OR drop_reason = 'secret') "
        # #768 1.2: a retracted message never re-enters a re-assembled thread.
        "AND retracted_at IS NULL AND NOT restricted_review "
        "ORDER BY sent_at NULLS LAST, id",
        (origin, key),
    ).fetchall()
    cols = (
        "id", "author_ref", "sent_at", "body_text", "raw", "drop_reason", "collected_at", "files",
    )
    return [dict(zip(cols, r, strict=True)) for r in rows]


def _clean_versions(conn: Any, origin: str, key: str, removed: Removed) -> None:
    """Take the same secrets out of the versions already made of this conversation."""
    clean = older_copy(removed)
    ids = thread_source_ids(conn, origin, key)
    # A reading that is replacing the passages goes first, so its new ones are cut too.
    conn.execute(
        "SELECT id FROM cmap.source WHERE id = ANY(%s::uuid[]) ORDER BY id FOR NO KEY UPDATE",
        (ids,),
    )
    for cid, text in conn.execute(
        "SELECT id, text FROM cmap.chunk WHERE source_id = ANY(%s::uuid[])", (ids,)
    ).fetchall():
        if clean(text) != text:
            conn.execute("UPDATE cmap.chunk SET text = %s WHERE id = %s", (clean(text), cid))
    # A sender's name may be the secret; the rows are written again below.
    conn.execute(
        "DELETE FROM cmap.conversation_messages WHERE source_id = ANY(%s::uuid[])", (ids,)
    )
    for eid, payload in conn.execute(
        "SELECT e.id, e.payload FROM cmap.extraction e JOIN cmap.chunk c ON c.id = e.chunk_id "
        "WHERE c.source_id = ANY(%s::uuid[])",
        (ids,),
    ).fetchall():
        if clean(payload) != payload:
            conn.execute(
                "UPDATE cmap.extraction SET payload = %s WHERE id = %s", (Json(clean(payload)), eid)
            )
    _clean_names(conn, ids, clean)
    store = storage_mod.get_storage()
    for source_id, path in conn.execute(
        "SELECT id::text, storage_path FROM cmap.source WHERE id = ANY(%s::uuid[]) "
        "AND storage_path LIKE 'cmap/%%/thread.json'",
        (ids,),
    ).fetchall():
        try:
            stored = json.loads(store.download(path))
        except storage_mod.StorageError as exc:
            if exc.status == 404:
                continue
            raise
        if clean(stored) != stored:
            data = json.dumps(clean(stored), ensure_ascii=False, indent=0).encode("utf-8")
            store.upload(path, data, "application/json")
        store_messages(conn, source_id, messages_in(json.dumps(clean(stored)).encode()))


def _clean_names(conn: Any, source_ids: list[str], clean: Callable[[Any], Any]) -> None:
    """Take the same secrets out of what was read from those versions (#520).

    A name that was the secret leaves its entry, and the entry loses that spelling.
    The mark must not stand there as a name: it would join unrelated things.
    """
    if not _graph_entities_exist(conn) or not all(
        _exists(conn, table) for table in ("cmap.relation", "cmap.entity_alias")
    ):
        return
    from brain.extract.normalize import normalize_name
    from brain.read.cleanup import drop_orphaned

    for rid, *old in conn.execute(
        "SELECT r.id, r.quote, r.description FROM cmap.relation r "
        "JOIN cmap.chunk c ON c.id = r.chunk_id WHERE c.source_id = ANY(%s::uuid[])",
        (source_ids,),
    ).fetchall():
        if clean(old) != old:
            conn.execute(
                "UPDATE cmap.relation SET quote = %s, description = %s WHERE id = %s",
                (*clean(old), rid),
            )
    left: set[str] = set()
    described: set[str] = set()  # an entry's description may repeat a quote
    for mid, kind, name, entity, *old in conn.execute(
        "SELECT m.id, m.entity_type, m.surface_name, m.entity_id::text, m.quote, m.description "
        "FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
        "WHERE c.source_id = ANY(%s::uuid[])",
        (source_ids,),
    ).fetchall():
        new = clean(old)
        if new != old:
            conn.execute(
                "UPDATE cmap.mention SET quote = %s, description = %s WHERE id = %s", (*new, mid)
            )
            if entity:
                described.add(entity)
        # A plain word can be a password on one line and an ordinary name on another.
        if clean(name) != name and name not in new[0]:
            conn.execute(
                "UPDATE cmap.mention SET surface_name = %s, normalized_name = %s, "
                "entity_id = NULL WHERE id = %s",
                (clean(name), normalize_name(clean(name), kind), mid),
            )
            if entity:
                left.add(entity)
    for eid, name, text, other in conn.execute(
        # Another name only for an entry that lost one: a large entry has very many mentions.
        "SELECT e.id, e.canonical_name, e.description, CASE WHEN e.id = ANY(%s::uuid[]) THEN "
        "(SELECT m.surface_name FROM cmap.mention m WHERE m.entity_id = e.id GROUP BY 1 "
        "ORDER BY count(*) DESC, 1 LIMIT 1) END FROM cmap.entity e WHERE e.id = ANY(%s::uuid[])",
        (sorted(left), sorted(left | described)),
    ).fetchall():
        shown = (other or clean(name)) if str(eid) in left and clean(name) != name else name
        if (shown, clean(text)) != (name, text):
            conn.execute(
                "UPDATE cmap.entity SET canonical_name = %s, description = %s WHERE id = %s",
                (shown, clean(text), eid),
            )
    drop_orphaned(conn, left)


def _apply_stripped(
    conn: Any,
    origin: str,
    key: str,
    fresh_rows: list[dict[str, Any]],
    pw_rows: list[dict[str, Any]],
    removed: Removed,
) -> None:
    if not removed.values:
        return
    if not removed.guessed:
        _clean_versions(conn, origin, key, removed)
        for fresh_r, pw_r in zip(fresh_rows, pw_rows, strict=True):
            old = (fresh_r["body_text"], fresh_r["raw"])
            new = (pw_r["body_text"], pw_r["raw"])
            if new != old:
                conn.execute(
                    "UPDATE cmap.intake_item SET body_text = %s, raw = %s, content_hash = %s "
                    "WHERE id = %s",
                    (
                        pw_r["body_text"],
                        Json(pw_r["raw"]),
                        _sha256(pw_r["body_text"] or ""),
                        fresh_r["id"],
                    ),
                )
                cuts = str(new).count(PASSWORD_REMOVED) - str(old).count(PASSWORD_REMOVED)
                logger.info("password check: stored message %s saved with %d cut(s)", fresh_r["id"], cuts)
    for fresh_r, pw_r in zip(fresh_rows, pw_rows, strict=True):
        fresh_r["body_text"] = pw_r["body_text"]
        fresh_r["raw"] = pw_r["raw"]


def _rows_erased(conn: Any, origin: str, key: str) -> bool:
    return origin == "email" and bool(
        conn.execute(
            "SELECT EXISTS (SELECT 1 FROM cmap.intake_item WHERE origin = 'email' "
            "AND thread_key = %s AND withdrawal_reason = 'mandatory_erasure')",
            (key,),
        ).fetchone()[0]
    )


def _drop_erased_body(rows: list[dict[str, Any]], erased: bool) -> list[dict[str, Any]]:
    if not erased:
        return rows
    return [
        {**r, "raw": {k: v for k, v in (r["raw"] or {}).items() if k != "body"}}
        for r in rows
    ]


def _prepare_ahead(
    conn: Any, origin: str, key: str, force: bool
) -> tuple[bool, list[dict[str, Any]], bool]:
    rows = _items(conn, origin, key)
    check_private = (
        force
        or applies(conn, origin, [r["collected_at"] for r in rows])
        or _must_check(conn, origin, key)
    )
    erased = check_private and _rows_erased(conn, origin, key)
    return check_private, rows, erased


def _strip_stored(conn: Any, origin: str, key: str, rows: list[dict[str, Any]]) -> None:
    """Take passwords out of messages stored before collection did it.

    The stored message changes too: the model may answer differently next time,
    and the conversation must not get a new version each time it does. A guess
    is never saved: it can hold a real number. The log says which messages were
    cut, so one can be fetched again from Teams or Outlook.
    """
    if origin not in ("email", "teams_chat"):
        return
    before = [(r["body_text"], r["raw"]) for r in rows]
    removed = strip_passwords(rows, conn)
    if not removed.values or removed.guessed:
        return
    _clean_versions(conn, origin, key, removed)
    for r, old in zip(rows, before, strict=True):
        if (r["body_text"], r["raw"]) != old:
            conn.execute(
                "UPDATE cmap.intake_item SET body_text = %s, raw = %s, content_hash = %s "
                "WHERE id = %s",
                (r["body_text"], Json(r["raw"]), _sha256(r["body_text"] or ""), r["id"]),
            )
            cuts = str((r["body_text"], r["raw"])).count(PASSWORD_REMOVED)
            cuts -= str(old).count(PASSWORD_REMOVED)
            logger.info("password check: stored message %s saved with %d cut(s)", r["id"], cuts)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stored_turns(conn: Any, origin: str, key: str, now: datetime) -> list[dict[str, Any]]:
    """The stored conversation as Oracle would read it, before the two checks."""
    rows = _items(conn, origin, key)
    return _turns(without_erased_quotes(conn, origin, key, rows), origin, now)


Sentence = tuple[str | None, str | None, str]


def _sentences(turns: list[dict[str, Any]]) -> set[Sentence]:
    """Identify a sentence in the message it came from, including the subject.

    The subject counts without "RE:", which a reply adds.
    """
    found = set()
    for t, _, text in _lines(turns):
        said, speaker = text.strip(), turns[t].get("speaker")
        if speaker == "Subject":
            said = _REPLY_PREFIX.sub("", said).lower()
        found.add((turns[t].get("timestamp"), speaker, said))
    return found


def _stored_version(conn: Any, source_id: str) -> tuple[str | None, list[dict[str, Any]]]:
    """One stored version of a conversation: its title and its messages."""
    title, path = conn.execute(
        "SELECT title, storage_path FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()
    data = json.loads(storage_mod.get_storage().download(path))
    return title, data["turns"] if isinstance(data, dict) else data


def _stored_sentences(conn: Any, source_id: str) -> set[Sentence]:
    title, turns = _stored_version(conn, source_id)
    return _sentences(with_title(turns, title))


def _withdraw_uncut(
    conn: Any, origin: str, key: str, keep: str | None, removed: set[Sentence] | None = None
) -> None:
    """Withdraw the versions that still hold private lines: uncut, or cut too little.

    Every version goes when the whole conversation is left out (no ``keep``).

    No ``replaced_by``: descriptions written from those lines go now. Reports wait
    to be asked about them when there is a cut version to go on with (``keep``).
    """
    ids = [i for i in thread_source_ids(conn, origin, key) if i != keep]
    live = conn.execute(
        "SELECT id::text, private_cut FROM cmap.source WHERE id = ANY(%s::uuid[]) "
        "AND retracted_at IS NULL",
        (ids,),
    ).fetchall()
    # A previous cut may have missed a sentence. A wholly private thread loses
    # every version, even those that passed an earlier line check.
    old = [
        sid for sid, cut in live
        if not cut or keep is None or (removed and removed & _stored_sentences(conn, sid))
    ]
    if old:
        retract_or_delete_source_data(
            conn, old, cut_by={i: keep for i in old} if keep else None
        )


def _must_check(conn: Any, origin: str, key: str) -> bool:
    """Whether the conversation is checked however old its messages are.

    An earlier version was cut or closed as private, or a held email was given back
    (``held_copies``): that one keeps its old collection date.
    """
    return origin in PRIVATE_TALK_ORIGINS and bool(
        conn.execute(
            "SELECT EXISTS (SELECT 1 FROM cmap.source WHERE id = ANY(%s::uuid[]) "
            "AND (private_cut OR quarantine_reason = 'private_paper')) "
            "OR EXISTS (SELECT 1 FROM cmap.intake_item WHERE origin = %s AND thread_key = %s "
            "AND retracted_at IS NULL AND withdrawal_evidence ? 'held_copy_released')",
            (thread_source_ids(conn, origin, key), origin, key),
        ).fetchone()[0]
    )


def _ask_ahead(
    conn: Any, origin: str, key: str, title: str | None, now: datetime, force: bool
) -> tuple[bool, list[dict[str, Any]], Cut | None]:
    """Ask what both checks need before the lock is taken; the answers are kept.

    Returns whether the conversation gets the private-talk check, the text that
    was checked, and what is left of it: None when this month's money is gone.
    """
    rows = _items(conn, origin, key)
    if origin in ("email", "teams_chat"):
        strip_passwords(rows, conn)
    if not (
        force
        or applies(conn, origin, [r["collected_at"] for r in rows])
        or _must_check(conn, origin, key)
    ):
        return False, [], None
    turns = with_title(_turns(without_erased_quotes(conn, origin, key, rows), origin, now), title)
    return True, turns, drop_private(conn, turns, origin)


def _settle_versions(
    conn: Any, origin: str, key: str, source_id: str, cut_lines: int, removed: set[Sentence]
) -> None:
    """Record this cut and withdraw versions that still hold private text.

    One with nothing to cut is not recorded: a later wording of the rule may find
    something in it, and then it is withdrawn too.
    """
    if not cut_lines:
        return
    conn.execute(
        "UPDATE cmap.source SET private_cut = true WHERE id = %s AND NOT private_cut",
        (source_id,),
    )
    # An uncut text is replaced for every conversation using it.
    settle_replaced(conn, thread_source_ids(conn, origin, key))
    _withdraw_uncut(conn, origin, key, source_id, removed)


def _stays_closed(conn: Any, source_id: Any, removed: set[Sentence]) -> bool:
    """Whether a conversation closed as private stays closed in its next version.

    It opens only when the check cut something the closed version still held.
    """
    row = conn.execute(
        "SELECT private_cut FROM cmap.source WHERE id = %s "
        "AND quarantine_reason = %s AND retracted_at IS NULL",
        (source_id, PRIVATE_PAPER),
    ).fetchone()
    if row is None:
        return False
    # One that was cut already is closed by hand for what is left of it.
    return row[0] or not removed or removed.isdisjoint(_stored_sentences(conn, source_id))


def _source_routing_for_tier(tier: str | None) -> tuple[str, bool]:
    if tier == "transactional_routine":
        return "rag_only", False
    return "full", True


Audience = tuple[str, list[str] | None, str | None]  # scope, who, reason


def email_visibility(
    conn: Any,
    key: str,
    scope: str,
    allowed: list[str] | None,
    qreason: str | None,
) -> tuple[str, list[str] | None, str | None]:
    """B1 Brain-use scope for one email thread (#768, owner ruling 2026-12-13).

    No user reads raw mail on any route (brain.mail_privacy); scope here only
    decides whether the Brain may use the thread. Recorded copies all lost or
    denied: quarantine. Legacy threads without copy records keep their scope
    until the one-time re-read establishes copies.
    """
    if scope == "quarantined":
        return scope, allowed, qreason
    total, usable = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE o.removed_at IS NULL "
        "AND COALESCE(f.state, 'fresh') <> 'denied' AND i.retracted_at IS NULL) "
        "FROM cmap.mail_occurrence o JOIN cmap.intake_item i ON i.id = o.intake_item_id "
        "LEFT JOIN cmap.mailbox_freshness f ON f.tenant_id = o.tenant_id "
        "AND f.mailbox = o.mailbox WHERE i.origin = 'email' AND i.thread_key = %s",
        (key,),
    ).fetchone()
    if total and not usable:
        return "quarantined", [], "no_usable_mail_copy"
    return scope, allowed, qreason


def _hidden_by_shared_text(
    conn: Any, origin: str, key: str, source_id: str, retracted_at: datetime
) -> bool:
    """True when another conversation's withdrawal retracted a source both used.

    Conversations with identical text share one source (#2030). This one may be
    rebuilt from its own mail, except after a mandatory erasure of any of them, while
    one is held for review, or when no mailbox copy of this one was ever recorded.
    ClickUp stays out: its withdrawals also carry task permissions.
    """
    if origin not in ("email", "teams_chat"):
        return False
    return conn.execute(
        "SELECT COALESCE(bool_and(i.withdrawal_reason IS DISTINCT FROM 'mandatory_erasure' "
        "AND NOT i.restricted_review) AND bool_or("
        "(i.suppress_recollect AND i.retracted_at = %(at)s) OR "
        "i.withdrawal_evidence->'restored_retractions' "
        "@> jsonb_build_array(%(at)s::timestamptz)), false) AND (%(o)s <> 'email' OR EXISTS ("
        "SELECT 1 FROM cmap.mail_occurrence o JOIN cmap.intake_item own "
        "ON own.id = o.intake_item_id "
        "WHERE own.origin = 'email' AND own.thread_key = %(k)s)) "
        "FROM cmap.intake_item i WHERE i.origin = %(o)s AND i.thread_key <> %(k)s "
        "AND i.thread_key IN ("
        "SELECT external_ref FROM cmap.source WHERE id = %(s)s "
        "UNION SELECT thread_key FROM cmap.intake_thread "
        "WHERE origin = %(o)s AND source_id = %(s)s "
        "UNION SELECT n.external_ref FROM cmap.source_version v "
        "JOIN cmap.source n ON n.id = v.source_id "
        "WHERE v.supersedes_source_id = %(s)s AND v.origin = 'intake_update')",
        {"o": origin, "k": key, "s": source_id, "at": retracted_at},
    ).fetchone()[0]


def _next_audience(
    conn: Any, origin: str, key: str, old_source: Any, closed: bool, given: Audience
) -> Audience:
    """Who may use the conversation's next version, from what the caller gave."""
    if closed:
        return "restricted", [], PRIVATE_PAPER
    if origin == "email":
        return email_visibility(conn, key, *given)
    if origin == "clickup" and given[0] == "workspace" and old_source:
        # The hourly run does not know a task's permission, so an audience that
        # was already narrowed stays as it is. One closed as private opens cut.
        held = conn.execute(
            "SELECT visibility_scope, allowed_employee_ids::text[], quarantine_reason "
            "FROM cmap.source WHERE id = %s AND (visibility_scope = 'restricted' "
            "OR (visibility_scope = 'quarantined' AND retracted_at IS NULL)) "
            "AND (quarantine_reason IS DISTINCT FROM %s OR retracted_at IS NOT NULL)",
            (old_source, PRIVATE_PAPER),
        ).fetchone()
        if held is not None:
            return held[0], held[1], held[2]
    return given


def _lost_its_text(conn: Any, source_id: str, data: bytes) -> bool:
    """Whether a value was taken out of a stored version that ``data`` still holds.

    ``_clean_versions`` changes the passages and the file, but the version keeps the
    hash of its first text. Once a number wrongly taken for a password is put back,
    the conversation has that hash again (#520).
    """
    row = conn.execute(
        "SELECT storage_path FROM cmap.source s WHERE id = %s AND EXISTS (SELECT 1 "
        "FROM cmap.chunk c WHERE c.source_id = s.id AND strpos(c.text, %s) > 0)",
        (source_id, PASSWORD_REMOVED),
    ).fetchone()
    if row is None:
        return False
    try:
        stored = storage_mod.get_storage().download(row[0])
    except storage_mod.StorageError as exc:
        if exc.status == 404:
            return False
        raise
    return json.loads(stored) != json.loads(data)


def store_version(
    conn: Any,
    data: bytes,
    *,
    origin: str,
    key: str | None,
    title: str | None,
    day: date | None,
    routing: tuple[str, bool],
    audience: Audience,
) -> str:
    """Store a rendered conversation as a new source; the caller queues its reading."""
    source_id = str(uuid.uuid4())
    storage_path = f"cmap/{source_id}/thread.json"
    storage_mod.get_storage().upload(storage_path, data, "application/json")
    conn.execute(
        "INSERT INTO cmap.source (id, kind, title, original_filename, storage_path, sha256, "
        "bytes, effective_date, date_origin, origin, external_ref, read_state, ingest_tier, map_eligible, "
        "visibility_scope, allowed_employee_ids, quarantine_reason) "
        "VALUES (%s, 'transcript', %s, 'thread.json', %s, %s, %s, %s, 'message_record', "
        "%s, %s, 'queued', %s, %s, %s, %s::uuid[], %s)",
        (
            source_id,
            (safe_title(title) or f"{origin} thread")[:300],
            storage_path,
            hashlib.sha256(data).hexdigest(),
            len(data),
            day,
            origin,
            key,
            *routing,
            *audience,
        ),
    )
    return source_id


def _link_version(
    conn: Any, source_id: str, old_source: Any, *, stored_before: bool = False
) -> None:
    """Record that ``source_id`` took the place of the conversation's version before it.

    Also when it was stored earlier: without the link nothing leads to the version
    before it any more, and it stays open (#520). On a return to an earlier version,
    break only the paths back to it from the outgoing version. Other conversations
    may still need their links to the same text, and while one uses it, it is not
    replaced (``settle_replaced``): call this once the conversation points to its version.
    """
    if old_source is None:  # a new conversation can start on a text others left
        settle_replaced(conn, [source_id])
        return
    if str(old_source) == source_id:
        return
    if stored_before:
        conn.execute(
            "WITH RECURSIVE history(id) AS ("
            "  SELECT %s::uuid UNION "
            "  SELECT v.supersedes_source_id FROM cmap.source_version v "
            "  JOIN history h ON v.source_id = h.id "
            "  WHERE v.origin = 'intake_update' AND v.supersedes_source_id <> %s"
            ") DELETE FROM cmap.source_version "
            "WHERE supersedes_source_id = %s AND origin = 'intake_update' "
            "AND source_id IN (SELECT id FROM history)",
            (old_source, source_id, source_id),
        )
    conn.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'intake_update', now()) ON CONFLICT DO NOTHING",
        (source_id, str(old_source)),
    )
    settle_replaced(conn, [str(old_source), source_id])


def _write_ingested(
    conn: Any,
    origin: str,
    key: str,
    title: str | None,
    now: datetime,
    *,
    old_source: Any,
    rows: list[dict[str, Any]],
    turns: list[dict[str, Any]],
    check_private: bool,
    checked: list[dict[str, Any]],
    cut_lines: int,
    tier: str | None,
    can_afford: Callable[[int], bool] | None,
    visibility_scope: str,
    allowed_employee_ids: list[str] | None,
    quarantine_reason: str | None,
) -> tuple[str, int]:
    rendered = json.dumps(turns, ensure_ascii=False, indent=0)
    data = rendered.encode("utf-8")
    if cut_lines:
        # Marked, so it is never taken for an older version with the same words.
        data = json.dumps(
            {"private_lines_removed": cut_lines, "turns": turns}, ensure_ascii=False, indent=0
        ).encode("utf-8")
    sha = hashlib.sha256(data).hexdigest()
    ingest_tier, raw_map_eligible = _source_routing_for_tier(tier)
    removed = _sentences(checked) - _sentences(with_title(turns, title)) if cut_lines else set()
    closed = check_private and _stays_closed(conn, old_source, removed)
    visibility_scope, allowed_employee_ids, quarantine_reason = _next_audience(
        conn, origin, key, old_source, closed,
        (visibility_scope, allowed_employee_ids, quarantine_reason),
    )
    scope, allowed, qreason = normalize_visibility(
        visibility_scope, allowed_employee_ids, quarantine_reason
    )
    map_eligible = enforce_map_eligibility(scope, raw_map_eligible)
    while True:
        existing = conn.execute(
            "SELECT id::text, ingest_tier, map_eligible, read_state, retracted_at "
            "FROM cmap.source WHERE sha256 = %s",
            (sha,),
        ).fetchone()
        if existing is None:
            break
        shared = False
        if existing[4] is None:
            if origin not in ("email", "teams_chat") or not _lost_its_text(
                conn, existing[0], data
            ):
                break
        else:
            # Item retraction timestamps the item and its source versions in the
            # same transaction. Only a version in this thread's history that was
            # retracted by such an operation may give way to a clean reassembly.
            item_retraction = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM cmap.intake_item "
                "WHERE origin = %s AND thread_key = %s AND ("
                "(suppress_recollect AND retracted_at = %s) OR "
                "withdrawal_evidence->'restored_retractions' "
                "@> jsonb_build_array(%s::timestamptz)))",
                (origin, key, existing[4], existing[4]),
            ).fetchone()[0]
            shared = not item_retraction and _hidden_by_shared_text(
                conn, origin, key, existing[0], existing[4]
            )
            if not (item_retraction or shared) or existing[0] not in thread_source_ids(
                conn, origin, key
            ):
                return "retracted", 0
        # Distinguish the new payload without erasing the previous version or
        # changing any turn. A retry derives the same hash and reuses it.
        data = json.dumps(
            {
                "reassembled_from": existing[0],
                # Its own source: a twin may have another audience (#2232).
                **({"conversation": key} if shared else {}),
                "turns": json.loads(rendered),
            },
            ensure_ascii=False,
            indent=0,
        ).encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
    if existing is not None and closed:
        if existing[0] != str(old_source):
            _set_visibility(conn, existing[0], scope, allowed, qreason, map_eligible)
    elif existing is not None and origin == "clickup":
        # Earlier wording may return to a version stored under another audience.
        own = conn.execute(
            "SELECT visibility_scope, allowed_employee_ids::text[], quarantine_reason "
            "FROM cmap.source WHERE id = %s",
            (existing[0],),
        ).fetchone()
        if scope == "workspace" and own[0] != "workspace":
            map_eligible = False
        elif (scope, allowed) != (own[0], own[1]):
            _set_visibility(conn, existing[0], scope, allowed, qreason, map_eligible)
    if existing is not None:
        existing_id, existing_tier, existing_map, existing_read_state, _ = existing
        promoting_to_full = (
            (existing_tier != "full" or not existing_map)
            and ingest_tier == "full"
            and map_eligible
        )
        needs_extract = promoting_to_full and existing_read_state == "read"
        if (
            ingest_tier == "full"
            and (existing_tier == "indexed_unextracted" or needs_extract)
            and get_settings().brain_legacy_graphrag_frozen
        ):
            # Leave indexed work for the unfreeze healer, including newly eligible threads.
            ingest_tier = "indexed_unextracted"
            needs_extract = False
        passages = 0
        if needs_extract:
            text_tokens = sum(count_tokens(turn["text"] or "") for turn in turns)
            passages = estimate_passages(text_tokens)
            if can_afford is not None and not can_afford(passages):
                return "capped", passages
            conn.execute(
                "UPDATE cmap.source SET ingest_tier = %s, map_eligible = %s, "
                "read_state = 'extracting', read_error = NULL WHERE id = %s",
                (ingest_tier, map_eligible, existing_id),
            )
            conn.execute(
                "INSERT INTO cmap.job (kind, payload) "
                "SELECT 'classify_extract', jsonb_build_object('source_id', %s::text) "
                "WHERE NOT EXISTS ("
                "  SELECT 1 FROM cmap.job "
                "  WHERE kind IN ('classify_extract', 'relations') "
                "    AND payload->>'source_id' = %s "
                "    AND state IN ('queued', 'running')"
                ")",
                (existing_id, existing_id),
            )
        else:
            conn.execute(
                "UPDATE cmap.source SET ingest_tier = %s, map_eligible = %s "
                "WHERE id = %s AND (ingest_tier IS DISTINCT FROM %s OR map_eligible IS DISTINCT FROM %s)",
                (ingest_tier, map_eligible, existing_id, ingest_tier, map_eligible),
            )
        conn.execute(
            "UPDATE cmap.intake_thread SET verdict = 'kept', source_id = %s, updated_at = now() "
            "WHERE origin = %s AND thread_key = %s",
            (existing_id, origin, key),
        )
        _link_version(conn, existing_id, old_source, stored_before=True)
        if check_private:
            _settle_versions(conn, origin, key, existing_id, cut_lines, removed)
        return "unchanged", passages
    text_tokens = sum(count_tokens(turn["text"] or "") for turn in turns)
    passages = estimate_passages(text_tokens)
    if can_afford is not None and not can_afford(passages):
        return "capped", passages
    started = safe_time(rows[0]["sent_at"], rows[0]["collected_at"], now)
    source_id = store_version(
        conn,
        data,
        origin=origin,
        key=key,
        title=title,
        day=started.astimezone(EASTERN).date(),
        routing=(ingest_tier, map_eligible),
        audience=(scope, allowed, qreason),
    )
    outcome = "created" if old_source is None else "versioned"
    conn.execute(
        "UPDATE cmap.intake_thread SET verdict = 'kept', source_id = %s, updated_at = now() "
        "WHERE origin = %s AND thread_key = %s",
        (source_id, origin, key),
    )
    _link_version(conn, source_id, old_source)
    if check_private:
        _settle_versions(conn, origin, key, source_id, cut_lines, removed)
    return outcome, passages


def _ingest_thread_pooled(
    origin: str,
    key: str,
    title: str | None,
    now: datetime,
    *,
    tier: str | None,
    can_afford: Callable[[int], bool] | None,
    visibility_scope: str,
    allowed_employee_ids: list[str] | None,
    quarantine_reason: str | None,
    force_private_check: bool,
    mark_ingested: bool,
    enqueue_read: bool,
) -> tuple[str, int]:
    pool = get_pool()
    for _attempt in range(MAX_RECHECK_ATTEMPTS):
        with pool.connection() as pre_conn:
            check_private, raw_rows, erased = _prepare_ahead(
                pre_conn, origin, key, force_private_check
            )
        pw_rows = copy.deepcopy(raw_rows)
        pw_removed: Removed | None = None
        checked: list[dict[str, Any]] = []
        private: Cut | None = None
        if any(r["drop_reason"] is None for r in raw_rows):
            if origin in ("email", "teams_chat"):
                pw_removed = strip_passwords(pw_rows, use_pool=True)
            if check_private:
                checked = with_title(
                    _turns(_drop_erased_body(pw_rows, erased), origin, now), title
                )
                private = drop_private(None, checked, origin)
                if private is None:
                    return "waiting", 0
        with pool.connection() as write_conn:
            lock_intake_source_changes(write_conn)
            thread = write_conn.execute(
                "SELECT verdict, source_id FROM cmap.intake_thread "
                "WHERE origin = %s AND thread_key = %s",
                (origin, key),
            ).fetchone()
            if thread is None or thread[0] != "kept":
                if mark_ingested:
                    write_conn.execute(_MARK_INGESTED, (origin, key))
                write_conn.commit()
                return "empty", 0
            old_source = thread[1]
            fresh_rows = _items(write_conn, origin, key)
            if not any(r["drop_reason"] is None for r in fresh_rows):
                if mark_ingested:
                    write_conn.execute(_MARK_INGESTED, (origin, key))
                write_conn.commit()
                return "empty", 0
            if fresh_rows != raw_rows:
                # Concurrent message arrived before the lock: release lock and
                # connection before re-running any AI check.
                write_conn.rollback()
                continue
            if origin in ("email", "teams_chat") and pw_removed is not None:
                _apply_stripped(write_conn, origin, key, fresh_rows, pw_rows, pw_removed)
            fresh_turns = _turns(
                without_erased_quotes(write_conn, origin, key, fresh_rows), origin, now
            )
            cut_lines = 0
            out_title = title
            out_turns = fresh_turns
            if check_private:
                if private is None or with_title(fresh_turns, title) != checked:
                    write_conn.rollback()
                    continue
                cut_lines = private.lines
                out_title, out_turns = split_title(private.turns)
                if not out_turns:
                    _withdraw_uncut(write_conn, origin, key, None)
                    if mark_ingested:
                        write_conn.execute(_MARK_INGESTED, (origin, key))
                    write_conn.commit()
                    return "empty", 0
            outcome, passages = _write_ingested(
                write_conn,
                origin,
                key,
                out_title,
                now,
                old_source=old_source,
                rows=fresh_rows,
                turns=out_turns,
                checked=checked,
                check_private=check_private,
                cut_lines=cut_lines,
                tier=tier,
                can_afford=can_afford,
                visibility_scope=visibility_scope,
                allowed_employee_ids=allowed_employee_ids,
                quarantine_reason=quarantine_reason,
            )
            if outcome == "capped":
                # Commit any password redactions applied before the cap check
                # (stored files were already cleaned); leave ingested_at unmarked
                # so the next run retries the thread.
                write_conn.commit()
                return outcome, passages
            if mark_ingested:
                write_conn.execute(_MARK_INGESTED, (origin, key))
            if enqueue_read and outcome in ("created", "versioned"):
                sid = write_conn.execute(
                    "SELECT source_id::text FROM cmap.intake_thread "
                    "WHERE origin = %s AND thread_key = %s",
                    (origin, key),
                ).fetchone()[0]
                insert_job(write_conn, "read_source", {"source_id": sid})
            write_conn.commit()
            return outcome, passages
    # Still racing after MAX_RECHECK_ATTEMPTS attempts; let the next tick retry.
    return "waiting", 0


def ingest_thread(
    conn: Any | None,
    origin: str,
    key: str,
    title: str | None,
    now: datetime,
    *,
    tier: str | None = None,
    can_afford: Callable[[int], bool] | None = None,
    visibility_scope: str = "workspace",
    allowed_employee_ids: list[str] | None = None,
    quarantine_reason: str | None = None,
    force_private_check: bool = False,
    mark_ingested: bool = False,
    enqueue_read: bool = False,
) -> tuple[str, int]:
    """Store one thread as a source. Returns (outcome, estimated passages).

    Pass ``conn=None`` to release connections and the global intake advisory
    lock before every AI call (retrying up to ``MAX_RECHECK_ATTEMPTS`` if the
    thread changes concurrently). Passing an explicit ``conn`` preserves the
    caller's transaction for direct-connection tests and callers.

    outcome: 'created', 'versioned', 'unchanged', 'empty', 'retracted', 'capped', or
    'waiting' when this month's money for the private-talk check is gone (or a
    concurrently changing thread exceeded ``MAX_RECHECK_ATTEMPTS``).
    """
    if conn is None:
        return _ingest_thread_pooled(
            origin,
            key,
            title,
            now,
            tier=tier,
            can_afford=can_afford,
            visibility_scope=visibility_scope,
            allowed_employee_ids=allowed_employee_ids,
            quarantine_reason=quarantine_reason,
            force_private_check=force_private_check,
            mark_ingested=mark_ingested,
            enqueue_read=enqueue_read,
        )
    check_private, checked, private = _ask_ahead(
        conn, origin, key, title, now, force_private_check
    )
    if check_private and private is None:
        return "waiting", 0
    lock_intake_source_changes(conn)
    thread = conn.execute(
        "SELECT verdict, source_id FROM cmap.intake_thread "
        "WHERE origin = %s AND thread_key = %s",
        (origin, key),
    ).fetchone()
    if thread is None or thread[0] != "kept":
        return "empty", 0
    old_source = thread[1]
    rows = _items(conn, origin, key)
    if not any(r["drop_reason"] is None for r in rows):
        return "empty", 0
    _strip_stored(conn, origin, key, rows)
    turns = _turns(without_erased_quotes(conn, origin, key, rows), origin, now)
    cut_lines = 0
    if check_private:
        turns = with_title(turns, title)
        if turns != checked:  # it changed before the lock was taken
            checked = turns
            private = drop_private(conn, turns, origin)
        if private is None:
            return "waiting", 0
        cut_lines = private.lines
        title, turns = split_title(private.turns)
        if not turns:
            _withdraw_uncut(conn, origin, key, None)
            return "empty", 0
    return _write_ingested(
        conn,
        origin,
        key,
        title,
        now,
        old_source=old_source,
        rows=rows,
        turns=turns,
        checked=checked,
        check_private=check_private,
        cut_lines=cut_lines,
        tier=tier,
        can_afford=can_afford,
        visibility_scope=visibility_scope,
        allowed_employee_ids=allowed_employee_ids,
        quarantine_reason=quarantine_reason,
    )


def run(
    settings: Settings,
    origin: str | None = None,
    limit: int | None = None,
    *,
    thread_prefix: str | None = None,
    days: int | None = None,
    run_gate: bool = True,
    max_seconds: float | None = None,
) -> dict[str, Any]:
    """Gate pending threads, then ingest kept threads until done or spend cap reached."""
    if thread_prefix is not None and not thread_prefix.strip():
        raise ValueError("the thread prefix must not be empty")
    if days is not None and days <= 0:
        raise ValueError("days must be positive")
    budget = RunBudget(intake_spend_cap(settings))
    now = datetime.now(UTC)
    since = now - timedelta(days=days) if days is not None else None
    counts: dict[str, Any] = {"estimated_usd": 0.0}
    pool = get_pool(settings)
    with pool.connection() as conn:
        # B2 (#768): blank any secret row an older collector re-filled.
        reblanked = conn.execute(
            "UPDATE cmap.intake_item SET body_text = '', raw = '{}'::jsonb, "
            "content_hash = encode(sha256(''::bytea), 'hex') "
            "WHERE drop_reason = 'secret' "
            "AND (body_text <> '' OR raw <> '{}'::jsonb)"
        ).rowcount
        conn.commit()
    if reblanked:
        counts["secret_reblanked"] = reblanked
    # The one-time legacy scan is retired from ingest runs (#768): all 330
    # legacy rows were blanked at 11:03 AM EST 2026-12-13, a batched rescan of
    # all 133,713 open intake rows found 0, and new rows are screened before
    # storage. screen_legacy_rows stays for a manual re-run.
    if run_gate:
        with pool.connection() as conn:
            gate_stats = gate_pending_threads(
                conn,
                settings,
                origin=origin,
                limit=limit
                or (GENERAL_RUN_GATE_THREADS if max_seconds is not None else None),
                thread_prefix=thread_prefix,
                since=since,
                budget=budget,
            )
            conn.commit()
        if gate_stats["judged"] or gate_stats["errors"]:
            counts["gate"] = gate_stats
        if gate_stats.get("left_at_cap"):
            counts["stopped_at_cap"] = True
        counts["gate_usd"] = round(budget.spent, 4)
    # Extraction gets what sorting left of this run's cap.
    cap = budget.remaining
    with pool.connection() as conn:
        threads = _threads(conn, origin, limit, thread_prefix, since=since)
    walk_started = time.monotonic()
    for th_origin, key, title, tier in threads:
        if max_seconds is not None and time.monotonic() - walk_started >= max_seconds:
            counts["stopped_at_time"] = True
            break
        with pool.connection() as conn:
            held = _held(conn, th_origin, key)
        if held:
            counts["held"] = counts.get("held", 0) + 1
            continue
        per_passage = estimated_usd_per_thread_passage(settings, tier)
        try:
            outcome, passages = ingest_thread(
                None,
                th_origin,
                key,
                title,
                now,
                tier=tier,
                can_afford=lambda p, rate=per_passage: (
                    counts["estimated_usd"] + p * rate <= cap
                ),
                enqueue_read=True,
            )
        except Exception as exc:
            # One thread that always fails must not be first in every run.
            # Money and a clash with another job are not the thread's fault.
            if not (is_billing_refusal(exc) or isinstance(exc, DeadlockDetected)):
                with pool.connection() as err_conn:
                    err_conn.execute(_MARK_INGESTED, (th_origin, key))
                    err_conn.commit()
            raise
        if outcome == "waiting":
            # Only this one waits, for next month's money (or a busy race); the rest go on.
            counts[outcome] = counts.get(outcome, 0) + 1
            continue
        if outcome == "capped":
            counts["stopped_at_cap"] = True
            break
        with pool.connection() as mark_conn:
            mark_conn.execute(_MARK_INGESTED, (th_origin, key))
            mark_conn.commit()
        cost = passages * per_passage
        if outcome in ("created", "versioned") or passages > 0:
            counts["estimated_usd"] += cost
        counts[outcome] = counts.get(outcome, 0) + 1
    counts["estimated_usd"] = round(counts["estimated_usd"], 4)
    return counts


def reread_price(
    settings: Settings, turns: list[dict[str, Any]], tier: str | None
) -> tuple[int, float]:
    """The passages a new version of this conversation has, and what reading them costs."""
    passages = estimate_passages(sum(count_tokens(turn["text"] or "") for turn in turns))
    return passages, passages * estimated_usd_per_thread_passage(settings, tier)


CUT_KIND = "cut_private_messages"
CUT_PER_JOB = 300  # each new version sets off linking, map and report work


def handle_cut_private_messages(job: dict[str, Any]) -> None:
    """Cut the private lines a finished ``check_private_messages`` job found.

    Payload: ``{"from_job": <its id>}``. Each run takes the next ``CUT_PER_JOB``
    conversations and queues the run after it. After a check of old copies
    (``brain.intake.old_copies``) it settles those instead. ``{"bring_back": [ids]}``
    undoes that for withdrawn copies.
    """
    from brain.intake import old_copies  # noqa: PLC0415  (it imports this module)

    payload = job.get("payload") or {}
    if payload.get("bring_back"):
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = payload || %s::jsonb WHERE id = %s",
                (Json({"report": old_copies.undo(conn, payload["bring_back"])}), job["id"]),
            )
            conn.commit()
        return
    start = int(payload.get("start") or 0)
    now = datetime.now(UTC)
    counts: dict[str, int] = {}
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT payload->'report' FROM cmap.job WHERE id = %s AND kind = %s "
            "AND state = 'done'",
            (payload["from_job"], PRIVATE_CHECK_KIND),
        ).fetchone()
        if row is None or row[0] is None:
            raise ValueError("from_job is not a finished check_private_messages job")
    report = row[0]
    covered = report.get("covered") or {}
    again = payload.get("again")
    found = again or [*covered, *report["cut_threads"]]
    changing: list[str] = []
    for one in found[start : start + CUT_PER_JOB]:
        if report.get("old_copies"):
            with get_pool().connection() as conn:
                outcome = old_copies.settle(conn, one, covered=one in covered)
                conn.commit()
        else:
            outcome = _cut_one_pooled(one, now)
            if outcome == "waiting" and money_stop() is None:
                changing.append(one)
        counts[outcome] = counts.get(outcome, 0) + 1
    end = min(start + CUT_PER_JOB, len(found))
    with get_pool().connection() as conn:
        if end < len(found):
            insert_job(conn, CUT_KIND, {"from_job": payload["from_job"], "start": end})
        if changing and not again:
            # It changed while it was checked. Once more as a cut: an ordinary read
            # does not check an old conversation. Still changing then: only counted.
            insert_job(conn, CUT_KIND, {"from_job": payload["from_job"], "again": changing})
        conn.execute(
            "UPDATE cmap.job SET payload = payload || %s::jsonb WHERE id = %s",
            (Json({"report": {**counts, "end": end, "of": len(found)}}), job["id"]),
        )
        conn.commit()
    logger.info("%s: %s", CUT_KIND, counts)


def _cut_one_pooled(thread_id: str, now: datetime) -> str:
    with get_pool().connection() as conn:
        thread = conn.execute(
            "SELECT origin, thread_key, title, tier FROM cmap.intake_thread "
            "WHERE id = %s AND verdict = 'kept'",
            (thread_id,),
        ).fetchone()
    if thread is None:
        return "gone"
    origin, key, title, tier = thread
    try:
        outcome, _ = ingest_thread(
            None, origin, key, title, now, tier=tier, force_private_check=True, enqueue_read=True
        )
    except Exception as exc:  # one bad conversation must not stop the rest
        if is_billing_refusal(exc):  # done ones are unchanged when the job runs again
            raise
        logger.warning("%s: thread %s failed: %s", CUT_KIND, thread_id, type(exc).__name__)
        return "failed"
    return outcome


def _parse_positive_int(raw: Any, field_name: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(f"{field_name} must be a positive integer")
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        try:
            val = int(raw)
        except ValueError as exc:
            raise ValueError(f"{field_name} must be a positive integer") from exc
    else:
        raise ValueError(f"{field_name} must be a positive integer")
    if val <= 0:
        raise ValueError(f"{field_name} must be a positive integer")
    return val


def handle_intake_ingest(job: dict[str, Any]) -> None:
    payload = job.get("payload") or {}
    days = _parse_positive_int(payload.get("days"), "days")
    limit = _parse_positive_int(payload.get("limit"), "limit")
    counts = run(
        get_settings(),
        payload.get("origin"),
        limit,
        thread_prefix=payload.get("thread_prefix"),
        days=days,
        max_seconds=None if payload.get("thread_prefix") else GENERAL_RUN_SECONDS,
    )
    logger.info("intake_ingest: %s", counts)
    if (
        payload.get("hourly_sweep") is True
        and "gate_usd" in counts
        and "estimated_usd" in counts
    ):
        with _cost_logs_lock:
            _recent_cost_logs.append(
                {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "gate_usd": counts["gate_usd"],
                    "estimated_usd": counts["estimated_usd"],
                }
            )


def maybe_queue_intake(settings: Settings | None = None) -> bool:
    """Schedule hourly intake, reusing an unclaimed collector sweep when available."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.brain_intake_enabled or not cfg.brain_intake_max_usd:
        return False
    with get_pool(cfg).connection() as conn:
        if not conn.execute(
            "SELECT pg_try_advisory_xact_lock(hashtext('cmap.intake.hourly_sweep'))"
        ).fetchone()[0]:
            return False
        already_scheduled = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'intake_ingest' "
            "AND payload @> jsonb_build_object('hourly_sweep', true) "
            "AND (state IN ('queued', 'running') "
            "OR finished_at > now() - make_interval(secs => %s)))",
            (INTAKE_SWEEP_SECONDS,),
        ).fetchone()[0]
        if already_scheduled:
            return False

        # Only the scheduler can mark a sweep as hourly. An unclaimed
        # collector sweep runs the same unscoped intake and can do that work.
        row = conn.execute(
            "UPDATE cmap.job SET payload = jsonb_build_object('hourly_sweep', true) "
            "WHERE id = (SELECT id FROM cmap.job WHERE kind = 'intake_ingest' "
            "AND state = 'queued' AND payload = '{}'::jsonb "
            "ORDER BY created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING id"
        ).fetchone()
        if row is not None:
            conn.commit()
            return True

        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) "
            "SELECT 'intake_ingest', jsonb_build_object('hourly_sweep', true) "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'intake_ingest' "
            "AND state IN ('queued', 'running') AND payload = '{}'::jsonb) RETURNING id"
        ).fetchone()
        conn.commit()
    return row is not None


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--origin", choices=["clickup", "teams_chat", "email"])
    ap.add_argument("--limit", type=int)
    ap.add_argument(
        "--days", type=int, help="Only ingest threads active within the last N days"
    )
    ap.add_argument(
        "--thread-prefix", help="Only import threads with this literal key prefix"
    )
    a = ap.parse_args(argv)
    result = run(
        get_settings(),
        a.origin,
        a.limit,
        thread_prefix=a.thread_prefix,
        days=a.days,
    )
    print(f"intake_ingest: {result}")


if __name__ == "__main__":
    main()
