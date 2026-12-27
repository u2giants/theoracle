"""Ask a report about the private lines cut from what it read (#1921).

A conversation stored again with private lines cut withdraws its older versions.
A report that used one is not thrown away at once: ``hold`` takes it off view and
job ``check_held_reports`` asks whether it says or implies any removed line. Only
a clear "no" puts it back, citing the cut version and marked for rewriting. A
"yes", an unsure or unusable answer or a failed check leaves it blank, as any
other withdrawal does.

The removed lines are every line of the withdrawn versions that the cut version
does not hold, read from the stored files for the one question. Neither they nor
the model's reply is logged or stored; cmap.private_check keeps the yes or no and
a hash of the question, under its own rule.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from psycopg.types.json import Json

from brain import ai_cost
from brain import storage as storage_mod
from brain.config import Settings, get_settings
from brain.db import get_pool, insert_job
from brain.intake import private_talk
from brain.intake.private_talk import (
    MONTHLY_USD,
    SEAT,
    TESTED_MODELS,
    PrivateTalkError,
)
from brain.llm import is_billing_refusal, message_content, parse_json_reply
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.text_util import split_sentences
from brain.visibility import PRIVATE_PAPER

logger = logging.getLogger(__name__)

KIND = "check_held_reports"
PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "private_report.md"
# Removed lines shown in one question; more than this takes further questions.
LINE_CHARS = 40_000
# Asked about a whole report at once, the model missed lines it repeated word for
# word; in pieces of this size it did not (evals/bakeoffs/held-reports-2026-12.md).
PIECE_CHARS = 2500
# A removed sentence this long found word for word needs no model to say so.
EXACT_CHARS = 12
THREADS = 2  # reports at a time
PIECE_THREADS = 6  # questions at a time for each
RULE = "report"  # in cmap.private_check
STORED_USD = 130.0  # in all, for the conversations that were already stored
EST_USD = 0.005  # one question, when the provider names no price


def hold(conn: Any, replaced: Mapping[str, str], *, stored: bool | None = None) -> None:
    """Take off view every report resting on an old version in ``replaced``.

    Runs inside the withdrawal's transaction, before its other reports are
    blanked. The caller commits.
    """
    from brain.intake.mail_copies import drop_reports_for_sources  # noqa: PLC0415

    if not replaced:
        return
    old = sorted(replaced)
    pairs = Json(dict(replaced))
    # A report already waiting takes the new pair along.
    conn.execute(
        "UPDATE cmap.held_report SET replaced = replaced || %s::jsonb "
        "WHERE source_ids && %s::uuid[] OR rewrite_sources && %s::uuid[] "
        "OR EXISTS (SELECT 1 FROM jsonb_each_text(replaced) e WHERE e.value = ANY(%s::text[]))",
        (pairs, old, old, old),
    )
    # Only written text waits; a stand-in is put together again from others.
    held = conn.execute(
        "INSERT INTO cmap.held_report AS h (community_id, title, report_md, findings, "
        "content_hash, incomplete, rewrite_sources, entity_ids, source_ids, "
        "closed, replaced, stored) "
        "SELECT c.id, c.title, c.report_md, c.findings, c.content_hash, c.incomplete, "
        "c.rewrite_sources, c.entity_ids, c.source_ids, "
        "ARRAY(SELECT x FROM unnest(c.source_ids) x WHERE NOT EXISTS (SELECT 1 "
        "FROM cmap.source s WHERE s.id = x AND s.visibility_scope = 'workspace' "
        "AND (s.retracted_at IS NULL OR x = ANY(%(old)s::uuid[])))), %(pairs)s::jsonb, "
        "COALESCE(%(stored)s, EXISTS (SELECT 1 FROM cmap.job "
        "WHERE kind = 'cut_private_messages' AND state = 'running')) "
        "FROM cmap.community c WHERE c.report_md IS NOT NULL AND c.content_hash IS NOT NULL "
        "AND c.source_ids IS NOT NULL AND (c.source_ids && %(old)s::uuid[] "
        "OR c.rewrite_sources && %(old)s::uuid[]) "
        # A build wrote the row again since it was first held: that text waits now.
        "ON CONFLICT (community_id) DO UPDATE SET title = EXCLUDED.title, "
        "report_md = EXCLUDED.report_md, findings = EXCLUDED.findings, "
        "content_hash = EXCLUDED.content_hash, incomplete = EXCLUDED.incomplete, "
        "rewrite_sources = EXCLUDED.rewrite_sources, entity_ids = EXCLUDED.entity_ids, "
        "source_ids = EXCLUDED.source_ids, closed = EXCLUDED.closed, "
        "replaced = h.replaced || EXCLUDED.replaced, stored = EXCLUDED.stored, "
        "held_at = now() "
        "RETURNING 1",
        {"old": old, "pairs": pairs, "stored": stored},
    ).fetchall()
    # The report's questions wait with it: citing a withdrawn version hides them.
    conn.execute(
        "UPDATE cmap.open_question q SET source_ids = ARRAY(SELECT DISTINCT x "
        "FROM unnest(q.source_ids || r.old) x) FROM (SELECT h.title, h.entity_ids, "
        "ARRAY(SELECT x FROM unnest(h.source_ids || COALESCE(h.rewrite_sources, '{}')) x "
        "WHERE x = ANY(%(old)s::uuid[])) AS old FROM cmap.held_report h "
        "WHERE h.source_ids && %(old)s::uuid[] OR h.rewrite_sources && %(old)s::uuid[]) r "
        "WHERE q.why = r.title AND q.entity_ids = r.entity_ids",
        {"old": old},
    )
    drop_reports_for_sources(conn, old)
    if held and not conn.execute(
        "SELECT 1 FROM cmap.job WHERE kind = %s AND state = 'queued' LIMIT 1", (KIND,)
    ).fetchone():
        insert_job(conn, KIND, {})


def _final(replaced: Mapping[str, str]) -> dict[str, str]:
    """Each old id with the last version that took its place."""
    final: dict[str, str] = {}
    for old, new in replaced.items():
        seen = {old}
        while new in replaced and new not in seen:
            seen.add(new)
            new = replaced[new]
        final[old] = new
    return final


def _turns(conn: Any, source_id: str) -> tuple[str | None, list[dict[str, Any]]]:
    """One stored version of a conversation: its title and its messages."""
    title, path = conn.execute(
        "SELECT title, storage_path FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()
    data = json.loads(storage_mod.get_storage().download(path))
    return title, data["turns"] if isinstance(data, dict) else data


def _sentences(turns: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [
        (str(turn.get("speaker")), sentence.strip())
        for turn in turns
        for line in (turn.get("text") or "").split("\n")
        for sentence in split_sentences(line)
    ]


def _said(conn: Any, source_id: str) -> tuple[str | None, list[tuple[str, str]]]:
    title, turns = _turns(conn, source_id)
    return title, _sentences(turns)


def removed_lines(conn: Any, old_ids: list[str], new_id: str) -> list[str]:
    """Every line of the versions ``old_ids`` that the cut version ``new_id`` lacks.

    Raises when a version cannot be read.
    """
    title, said = _said(conn, new_id)
    # By speaker too: another person saying the same words does not keep them.
    kept = set(said)
    gone: dict[str, None] = {}
    for old_id in old_ids:
        old_title, old_said = _said(conn, old_id)
        if old_title and old_title != title:
            gone[f"Subject: {old_title}"] = None
        for speaker, sentence in old_said:
            if (speaker, sentence) not in kept:
                gone[f"{speaker}: {sentence}"] = None
    return list(gone)


def lost_nothing(conn: Any, cut_by: Mapping[str, str]) -> dict[str, str]:
    """The pairs of ``cut_by`` whose newer version says every line of the older one.

    A report resting on such an older version has nothing to be asked about: it
    stays, as after a plain replacement. An unreadable version is not one.
    """
    same: dict[str, str] = {}
    for old, new in cut_by.items():
        try:
            if not removed_lines(conn, [old], new):
                same[old] = new
        except Exception as exc:  # the type only: the message could quote a line
            logger.warning("%s: a version was not compared: %s", KIND, type(exc).__name__)
    return same


# Written reports resting on a source closed as private and never asked about it.
_CLOSED_SQL = (
    "SELECT c.id::text, s.id::text, s.kind, length(c.report_md) FROM cmap.community c "
    "CROSS JOIN LATERAL unnest(c.source_ids) x JOIN cmap.source s ON s.id = x "
    "WHERE c.report_md IS NOT NULL AND c.content_hash IS NOT NULL "
    "AND s.retracted_at IS NULL AND s.visibility_scope <> 'workspace' "
    "AND s.quarantine_reason = %s AND NOT s.id = ANY(COALESCE(c.cleared_ids, '{}'))"
)


def ask_closed(conn: Any, write: bool) -> dict[str, int]:
    """Count the reports resting on sources already closed; with ``write``, hold them.

    For conversations and files closed without the reports being blanked. Each
    report then waits for the same check as after a cut. The caller commits.
    """
    rows = conn.execute(_CLOSED_SQL, (PRIVATE_PAPER,)).fetchall()
    reports = {report: chars for report, _, _, chars in rows}
    sources = {source: kind for _, source, kind, _ in rows}
    found = {
        "reports": len(reports),
        "sources": len(sources),
        "conversations": sum(kind == "transcript" for kind in sources.values()),
        "pieces": sum(chars // PIECE_CHARS + 1 for chars in reports.values()),
    }
    if write and sources:
        hold(conn, {source: source for source in sources}, stored=True)
    return found


def _private_lines(conn: Any, source_id: str) -> list[str]:
    """What is private in a source that is closed and has no cut version.

    For a conversation, the lines the filter would cut; for a file, all of it.
    Raises when that cannot be told.
    """
    kind, origin = conn.execute(
        "SELECT kind, origin FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()
    if kind == "transcript" and origin in private_talk.ORIGINS:
        title, turns = _turns(conn, source_id)
        whole = private_talk.with_title(turns, title)
        result = private_talk.drop_private(conn, whole, origin)
        if result is None:
            raise private_talk.PrivateTalkError("this month's money is spent")
        kept = set(_sentences(result.turns))
        return [f"{who}: {said}" for who, said in _sentences(whole) if (who, said) not in kept]
    text = conn.execute(
        "SELECT string_agg(text, chr(10) ORDER BY ordinal) FROM cmap.chunk WHERE source_id = %s",
        (source_id,),
    ).fetchone()[0]
    if not text:
        raise private_talk.PrivateTalkError("the closed file has no text to ask about")
    return [
        f"File: {sentence.strip()}"
        for line in text.split("\n")
        for sentence in split_sentences(line)
    ]


def _plain(text: str) -> str:
    return " ".join(text.casefold().split())


def _repeated(report: str, lines: list[str]) -> bool:
    """Whether the report holds a removed sentence word for word."""
    plain = _plain(report)
    said = (_plain(line.split(": ", 1)[-1]) for line in lines)
    return any(len(sentence) >= EXACT_CHARS and sentence in plain for sentence in said)


def _pieces(report: str) -> list[str]:
    """The report in stretches of whole sentences, each short enough to read closely."""
    out: list[str] = []
    held = ""
    for line in report.split("\n"):
        for sentence in split_sentences(line):
            if held and len(held) + len(sentence) > PIECE_CHARS:
                out.append(held)
                held = ""
            held += sentence.strip() + "\n"
    return [*out, held] if held else out


def _clean(cfg: Settings, report: str, lines: list[str], stored: bool) -> bool:
    """True only when no piece of the report says or implies any removed line."""
    if _repeated(report, lines):
        return False
    asked = [(piece, stretch) for piece in _pieces(report) for stretch in _stretches(lines)]
    if not asked:
        return True
    with ThreadPoolExecutor(min(PIECE_THREADS, len(asked))) as pool:
        answers = list(pool.map(lambda one: _asked(cfg, one[0], one[1], stored), asked))
    return not any(answers)


def _stretches(lines: list[str]) -> list[str]:
    out: list[str] = []
    held = ""
    for line in lines:
        if held and len(held) + len(line) > LINE_CHARS:
            out.append(held)
            held = ""
        held += line + "\n"
    return [*out, held] if held else out


def _money_left(conn: Any, stored: bool) -> bool:
    if stored:
        spent = conn.execute(
            "SELECT COALESCE(sum(usd), 0) FROM cmap.private_check WHERE stored"
        ).fetchone()[0]
        return spent < STORED_USD
    spent = conn.execute(
        "SELECT COALESCE(sum(usd), 0) FROM cmap.private_check WHERE NOT stored "
        "AND rule IN ('private', %s) AND checked_at >= date_trunc('month', now())",
        (RULE,),
    ).fetchone()[0]
    return spent < MONTHLY_USD


def says(cfg: Settings, report: str, lines: str) -> tuple[bool, float]:
    """Ask once. False only when the model clearly answers that the report says none of it."""
    template = PROMPT_PATH.read_text(encoding="utf-8")
    before, after = template.split("{{lines}}")
    middle, end = after.split("{{report}}")
    body = stage_chat(
        SEAT,
        [{"role": "user", "content": before + lines + middle + report + end}],
        cfg,
        max_tokens=6000,
        reasoning={"effort": "low"},
        response_format={"type": "json_object"},
        timeout=120.0,
        error_cls=PrivateTalkError,
        label="private report",
        tested_models=TESTED_MODELS,
    )
    cost = ai_cost.reply_cost(body, str(body.get("model") or stage_model(cfg, SEAT) or ""))
    try:
        answer = parse_json_reply(message_content(body))["says_or_implies"] is not False
    except (ValueError, KeyError, TypeError, AttributeError):
        answer = True  # no usable answer: the report does not come back
    return answer, EST_USD if cost is None else cost


def _asked(cfg: Settings, report: str, lines: str, stored: bool) -> bool:
    """``says``, within the money limits; no money left counts as yes."""
    sha = hashlib.sha256(
        "\0".join([PROMPT_PATH.read_text(encoding="utf-8"), lines, report]).encode("utf-8")
    ).hexdigest()
    with get_pool().connection() as conn:
        kept = conn.execute(
            "SELECT marks->>'says' FROM cmap.private_check "
            "WHERE question_sha256 = %s AND rule = %s",
            (sha, RULE),
        ).fetchone()
        if kept is not None:
            return kept[0] != "false"
        if not _money_left(conn, stored):
            return True
    answer, usd = says(cfg, report, lines)
    with get_pool().connection() as conn:
        conn.execute(
            "INSERT INTO cmap.private_check (question_sha256, rule, marks, usd, stored) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (sha, RULE, Json({"says": answer}), usd, stored),
        )
    return answer


def _text(conn: Any, community_id: str) -> str:
    """Everything that would be shown again: title, text, findings and questions."""
    title, report_md, findings = conn.execute(
        "SELECT title, report_md, findings FROM cmap.held_report WHERE community_id = %s",
        (community_id,),
    ).fetchone()
    questions = conn.execute(
        "SELECT q.question FROM cmap.open_question q JOIN cmap.held_report h "
        "ON q.why = h.title AND q.entity_ids = h.entity_ids WHERE h.community_id = %s",
        (community_id,),
    ).fetchall()
    said = [str((f or {}).get("text") or "") for f in findings or [] if isinstance(f, dict)]
    return "\n".join(
        [str(title or ""), str(report_md), *said, *(r[0] for r in questions)]
    )


def _put_back(
    conn: Any, community_id: str, replaced: Mapping[str, str], asked_closed: set[str]
) -> bool:
    """Show the held text again, citing the cut versions; False if it may not be.

    Not when a source was withdrawn or closed for another reason meanwhile.
    """
    from brain.intake.mail_copies import keep_replaced_reports  # noqa: PLC0415

    source_ids, closed = conn.execute(
        "SELECT source_ids::text[], closed::text[] FROM cmap.held_report "
        "WHERE community_id = %s",
        (community_id,),
    ).fetchone()
    final = _final(replaced)
    lineage = {final.get(source_id, source_id) for source_id in source_ids}
    closed_now = {final.get(source_id, source_id) for source_id in closed}
    # Sources first, as a withdrawal takes them: one still committing is waited
    # for, and one that comes later waits and then finds the report written.
    live = dict(
        conn.execute(
            "SELECT id::text, visibility_scope FROM cmap.source "
            "WHERE id = ANY(%s::uuid[]) AND retracted_at IS NULL FOR SHARE",
            (sorted(lineage),),
        ).fetchall()
    )
    if len(live) != len(lineage) or any(live[s] != "workspace" for s in lineage - closed_now):
        return False
    restored = conn.execute(
        "UPDATE cmap.community c SET title = h.title, report_md = h.report_md, "
        "findings = h.findings, content_hash = h.content_hash, incomplete = h.incomplete, "
        "rewrite_sources = h.rewrite_sources, source_ids = h.source_ids, "
        "entity_ids = h.entity_ids, cleared_ids = %s::uuid[], "
        # A department has one row for ever, so it rejoins the current map.
        # A topic or company row may have been replaced meanwhile: it stays.
        "graph_version = CASE WHEN c.level = 1 THEN GREATEST(c.graph_version, "
        "(SELECT max(n.graph_version) FROM cmap.community n)) ELSE c.graph_version END "
        "FROM cmap.held_report h WHERE h.community_id = c.id AND c.id = %s "
        # Blank or a stand-in: a build that wrote the row since keeps its text.
        "AND c.content_hash IS NULL RETURNING h.entity_ids, h.title",
        (sorted(asked_closed & lineage) or None, community_id),
    ).fetchone()
    if restored is None:
        return False
    entity_ids, title = restored
    keep_replaced_reports(conn, final, only=community_id)
    # No translation comes back: only the English text was asked about.
    conn.execute(
        "DELETE FROM cmap.translation WHERE kind = 'community' AND ref_id = %s",
        (community_id,),
    )
    for old, new in final.items():
        conn.execute(
            "UPDATE cmap.open_question SET source_ids = array_replace(source_ids, %s::uuid, "
            "%s::uuid) WHERE why = %s AND entity_ids = %s AND %s::uuid = ANY(source_ids)",
            (old, new, title, entity_ids, old),
        )
    return True


_HELD_SQL = (
    "SELECT replaced, content_hash, md5(report_md), source_ids::text[], "
    "rewrite_sources::text[], stored FROM cmap.held_report WHERE community_id = %s"
)


def _check(cfg: Settings, community_id: str) -> str:
    with get_pool().connection() as conn:
        row = conn.execute(_HELD_SQL, (community_id,)).fetchone()
    if row is None:
        return "gone"
    replaced, content_hash, text_hash, source_ids, rewrite, stored = row
    final = _final(replaced)
    rests_on = set(source_ids) | set(rewrite or [])
    # Each cut conversation the report used, by its last version.
    targets = {new for old, new in final.items() if old in rests_on}
    closed: set[str] = set()
    try:
        lines: dict[str, None] = {}
        with get_pool().connection() as conn:
            closed = {
                str(r[0])
                for r in conn.execute(
                    "SELECT id::text FROM cmap.source WHERE id = ANY(%s::uuid[]) "
                    "AND visibility_scope <> 'workspace'",
                    (sorted(targets),),
                ).fetchall()
            }
            # Compare each cut before following the citation to a later copy,
            # which may contain a line the cut removed.
            comparisons: dict[str, list[str]] = {}
            for old, new in replaced.items():
                if final[old] in targets and old != new:
                    comparisons.setdefault(new, []).append(old)
            for new, old_ids in sorted(comparisons.items()):
                lines.update(dict.fromkeys(removed_lines(conn, sorted(old_ids), new)))
            for target in sorted(closed):
                lines.update(dict.fromkeys(_private_lines(conn, target)))
            report = _text(conn, community_id)
        # No connection is held while the model answers: the job pool is shared.
        clean = bool(targets) and _clean(cfg, report, list(lines), stored)
    except Exception as exc:  # a failed check blanks, as the withdrawal would
        if is_billing_refusal(exc):  # it stays off view and is asked later
            raise
        # The type only: the message could quote a line.
        logger.warning("%s: a check failed: %s", KIND, type(exc).__name__)
        clean = False
    with get_pool().connection() as conn:
        held = conn.execute(_HELD_SQL + " FOR UPDATE", (community_id,)).fetchone()
        if held is None:
            return "gone"
        # Cut again, or another text held, while we asked: the next run asks anew.
        if held[:3] != (replaced, content_hash, text_hash):
            return "again"
        put_back = clean and _put_back(conn, community_id, replaced, closed)
        conn.execute("DELETE FROM cmap.held_report WHERE community_id = %s", (community_id,))
    return "kept" if put_back else "blank"


def handle_check_held_reports(job: dict[str, Any]) -> None:
    """Ask every waiting report about all the lines removed from what it read.

    With payload ``closed``, first count the reports resting on sources already
    closed; with ``write`` too, hold them and ask.
    """
    cfg = get_settings()
    payload = job.get("payload") or {}
    if payload.get("texts"):
        # The reports that already have text: count, and with ``write`` check (#1921).
        from brain.intake import report_check  # noqa: PLC0415  (it imports this module)

        found = report_check.check_stored(bool(payload.get("write")))
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = payload || %s::jsonb WHERE id = %s",
                (Json({"texts_found": found}), job["id"]),
            )
            conn.commit()
        logger.info("%s: texts %s", KIND, found)
        return
    if payload.get("closed"):
        write = bool(payload.get("write"))
        with get_pool().connection() as conn:
            found = ask_closed(conn, write)
            conn.execute(
                "UPDATE cmap.job SET payload = payload || %s::jsonb WHERE id = %s",
                (Json({"closed_found": found}), job["id"]),
            )
            conn.commit()
        logger.info("%s: closed %s", KIND, found)
        if not write:
            return
    with get_pool().connection() as conn:
        waiting = [
            r[0]
            for r in conn.execute(
                "SELECT community_id::text FROM cmap.held_report h ORDER BY "
                "EXISTS (SELECT 1 FROM unnest(h.closed) x WHERE "
                "strpos(COALESCE(h.findings::text, ''), x::text) > 0) DESC, "
                "held_at, community_id"
            ).fetchall()
        ]
    with ThreadPoolExecutor(THREADS) as pool:
        outcomes = Counter(pool.map(lambda c: _check(cfg, c), waiting))
    with get_pool().connection() as conn:
        if outcomes["again"]:
            insert_job(conn, KIND, {})
        conn.execute(
            "UPDATE cmap.job SET payload = payload || %s::jsonb WHERE id = %s",
            (Json({"report": dict(outcomes)}), job["id"]),
        )
        conn.commit()
    logger.info("%s: %s", KIND, dict(outcomes))
