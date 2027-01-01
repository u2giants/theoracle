"""Ask a report about the private lines cut from what it read (#1921).

A conversation stored again with private lines cut withdraws its older versions.
A report that used one is not thrown away at once: ``hold`` takes it off view and
job ``check_held_reports`` asks which of its lines say or imply a removed line.
Each line it names is asked about again, alone with that removed line, and stays
on a clear no.
It comes back without those lines, citing the cut version and marked for
rewriting. It stays blank, as after any other withdrawal, when the title or
summary says it, or when the answer cannot be read, a check fails or there is no
money to ask.

The removed lines are every line of the withdrawn versions that the cut version
does not hold, read from the stored files for the one question. Neither they nor
the model's reply is logged or stored; cmap.private_check keeps the numbers of
the report lines named and a hash of the question, under its own rule.

A message found in Junk or Deleted Items withdraws its conversation before there
is a version without it. Reports resting on it wait the same way (``hold_removed``)
until the conversation is rebuilt (``arrived``). The question then is another: a
line goes when it rests on a deleted line and neither the rebuilt conversation nor
another source it cites says it. Until then the report stays off view. After a
deletion, no money or no answer is not a verdict: the report goes on waiting and
a later run asks again. A reply that cannot be read is asked for once more. The full build also queues one check
when reports wait and there is money, and the check counts why each still waits.

A conversation with no message left is never rebuilt (``_emptied``). The same
question is asked at once, with every line of it as deleted and nothing of it
remaining, and the report no longer cites it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from pathlib import Path
from typing import Any

from psycopg.types.json import Json

from brain import ai_cost
from brain import storage as storage_mod
from brain.config import Settings, get_settings
from brain.db import get_pool, insert_job
from brain.intake import first_look, private_talk
from brain.intake.private_talk import (
    MONTHLY_USD,
    SEAT,
    TESTED_MODELS,
    PrivateTalkError,
)
from brain.llm import is_billing_refusal, message_content, parse_json_reply
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.text_util import count_units, split_sentences
from brain.visibility import PRIVATE_PAPER

logger = logging.getLogger(__name__)

KIND = "check_held_reports"
PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "private_report.md"
DELETED_PATH = PROMPT_PATH.with_name("removed_report.md")
ELSEWHERE_PATH = PROMPT_PATH.with_name("removed_elsewhere.md")
TELLS_PATH = PROMPT_PATH.with_name("confirm_deleted.md")
TELLS_PLACE_PATH = PROMPT_PATH.with_name("confirm_deleted_place.md")
CONFIRM_PATH = PROMPT_PATH.with_name("confirm_line.md")
REPEAT_PATH = PROMPT_PATH.with_name("confirm_repeat.md")
PLACE_PATH = PROMPT_PATH.with_name("confirm_place.md")
PLACE_WORDS = 30  # a longer line says for itself what it is about
HEADED_WORDS = 8  # so short a line is shown to the first question with its heading
# Removed lines shown in one question; more than this takes further questions.
LINE_CHARS = 40_000
# Asked about a whole report at once, the model missed lines it repeated word for
# word; in pieces of this size it did not (evals/bakeoffs/held-reports-2026-12.md).
PIECE_CHARS = 2500
# A removed sentence this long found word for word needs no model to say so.
EXACT_CHARS = 12
# One of fewer words than this is often a name or a job title in a signature, so it
# is confirmed first; it can also be the private fact itself (a pay figure).
EXACT_WORDS = 3
# A shorter one this long names a line that repeats it as whole words.
NAMED_CHARS = 4
THREADS = 2  # reports at a time
PIECE_THREADS = 6  # questions at a time for each
# A line that says what the lines under it are about: a heading or a lead-in.
_OVER = re.compile(r"\s*(?:#|\*\*[^*]+\*\*\s*$)|.*:[*\s]*$")
RULE = "report"  # in cmap.private_check
STORED_USD = 130.0  # in all, for the conversations that were already stored
EST_USD = 0.005  # one question, when the provider names no price


def hold_removed(conn: Any, source_ids: Sequence[str]) -> None:
    """Hold the reports resting on versions about to go with a deleted message.

    There is nothing to ask them about until ``arrived``.
    """
    ids = [str(s) for s in source_ids]
    if ids:
        hold(conn, {s: s for s in ids}, removed=ids)


def queue_check(conn: Any, versions: Sequence[str]) -> None:
    """Ask soon about reports waiting on a conversation that now has no message.

    ``arrived`` asks once a conversation is rebuilt; one with no message left
    never is. Call once the deleted message is withdrawn.
    """
    held = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT x::text FROM cmap.held_report h, unnest(h.removed) x "
            "WHERE x = ANY(%s::uuid[])",
            ([str(v) for v in versions],),
        ).fetchall()
    ]
    if held and _emptied(conn, held):
        _queue(conn)


def _emptied(conn: Any, source_ids: Sequence[str]) -> set[str]:
    """Those of ``source_ids`` whose conversation has no message left to rebuild from.

    Only when its messages are known and every one is withdrawn: otherwise the
    reports go on waiting. Lost access and erasure never get here: they drop the
    waiting reports.
    """
    rows = conn.execute(
        "WITH RECURSIVE later(root, id) AS ("
        "  SELECT x, x FROM unnest(%s::uuid[]) x UNION "
        "  SELECT l.root, v.source_id FROM later l JOIN cmap.source_version v "
        "  ON v.supersedes_source_id = l.id AND v.origin = 'intake_update'"
        "), keys AS ("
        "  SELECT l.root, t.origin, t.thread_key FROM later l "
        "  JOIN cmap.intake_thread t ON t.source_id = l.id "
        "  UNION SELECT l.root, s.origin, s.external_ref FROM later l "
        "  JOIN cmap.source s ON s.id = l.id"
        ") SELECT k.root::text FROM keys k "
        "JOIN cmap.source s ON s.id = k.root AND s.retracted_at IS NOT NULL "
        "JOIN cmap.intake_item i ON i.origin = k.origin AND i.thread_key = k.thread_key "
        "GROUP BY k.root HAVING bool_and(i.retracted_at IS NOT NULL)",
        (list(source_ids),),
    ).fetchall()
    return {r[0] for r in rows}


def _resting_alone(
    findings: Any,
    final: Mapping[str, str],
    lost: set[str],
    heads: list[str],
    body: list[str],
) -> list[str] | None:
    """The lines stating a finding that only ``lost`` sources back; None for a head.

    These go whatever the model says of them.
    """
    stated = [
        part.strip()
        for f in findings or []
        if isinstance(f, dict)
        and f.get("source_ids")
        and {final.get(str(s), str(s)) for s in f["source_ids"]} <= lost
        for part in str(f.get("text") or "").split("\n")
        if part.strip()
    ]
    if any(one in head for one in stated for head in heads):
        return None
    return [line for line in body if any(one in line for one in stated)]


def arrived(conn: Any, old_id: str, new_id: str) -> None:
    """The rebuilt version ``new_id`` of a conversation is stored: ask what waited."""
    if conn.execute(
        # hold_removed can hold several versions at once. Resolve only pending
        # links in this history, leaving earlier completed comparisons intact.
        "WITH RECURSIVE history(id) AS ("
        "  SELECT %(old)s::uuid UNION "
        "  SELECT v.supersedes_source_id FROM cmap.source_version v "
        "  JOIN history h ON h.id = v.source_id WHERE v.origin = 'intake_update'"
        "), pending AS ("
        "  SELECT r.community_id, jsonb_object_agg(h.id::text, %(new)s::text) AS pairs "
        "  FROM cmap.held_report r JOIN history h ON h.id = ANY(r.removed) "
        "  WHERE r.replaced->>h.id::text = h.id::text GROUP BY r.community_id"
        ") UPDATE cmap.held_report r SET replaced = r.replaced || p.pairs "
        "FROM pending p WHERE r.community_id = p.community_id RETURNING 1",
        {"old": old_id, "new": new_id},
    ).fetchall():
        _queue(conn)


def _queue(conn: Any) -> None:
    # One put off for long (a month, an older release) must not stand in for this one.
    if not conn.execute(
        "SELECT 1 FROM cmap.job WHERE kind = %s AND state = 'queued' "
        "AND run_after <= now() + interval '30 minutes' LIMIT 1",
        (KIND,),
    ).fetchone():
        insert_job(conn, KIND, {})


def queue_nightly(conn: Any) -> None:
    """The full build's one check for waiting reports, while there is money (#520).

    Nothing else starts one again after no money or no answer.
    """
    kinds = conn.execute("SELECT DISTINCT stored FROM cmap.held_report").fetchall()
    if any(_money_left(conn, stored) for (stored,) in kinds):
        _queue(conn)


# A report's questions carry its title as their ``why`` and the fingerprint of
# its members (sql/197). Lists run to 400,000 ids, so only fingerprints are
# compared (#1920): a report's is made once, in the materialized ``r``, and a
# question's is stored as it is written. Its own list only names what it is about
# (sql/203), so never match a report by that list. One with no stored
# fingerprint was written the old way and is read from its list, so that it can
# never be missed. ``why`` has a hash index (sql/178): free text, no limit.
_REPORT_KEY = "md5({}entity_ids::text)::uuid AS list_key"
QUESTION_KEY = (
    "COALESCE((SELECT k.list_key FROM cmap.question_list_key k "
    "WHERE k.question_id = q.id), md5(q.entity_ids::text)::uuid)"
)
_SAME_ENTITIES = f"{QUESTION_KEY} = r.list_key"
_ASKED = (
    f"WITH r AS MATERIALIZED (SELECT title, {_REPORT_KEY.format('')} "
    "FROM cmap.held_report WHERE community_id = %s) "
    "SELECT q.question FROM cmap.open_question q JOIN r "
    f"ON q.why = r.title AND {_SAME_ENTITIES}"
)


def hold(
    conn: Any,
    replaced: Mapping[str, str],
    *,
    stored: bool | None = None,
    removed: Sequence[str] = (),
) -> None:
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
        "UPDATE cmap.held_report SET replaced = replaced || %s::jsonb, "
        "removed = removed || %s::uuid[] "
        "WHERE source_ids && %s::uuid[] OR rewrite_sources && %s::uuid[] "
        "OR EXISTS (SELECT 1 FROM jsonb_each_text(replaced) e WHERE e.value = ANY(%s::text[]))",
        (pairs, list(removed), old, old, old),
    )
    # Only written text waits; a stand-in is put together again from others.
    held = conn.execute(
        "INSERT INTO cmap.held_report AS h (community_id, title, report_md, findings, "
        "content_hash, incomplete, rewrite_sources, entity_ids, source_ids, "
        "closed, replaced, stored, removed) "
        "SELECT c.id, c.title, c.report_md, c.findings, c.content_hash, c.incomplete, "
        "c.rewrite_sources, c.entity_ids, c.source_ids, "
        "ARRAY(SELECT x FROM unnest(c.source_ids) x WHERE NOT EXISTS (SELECT 1 "
        "FROM cmap.source s WHERE s.id = x AND s.visibility_scope = 'workspace' "
        "AND (s.retracted_at IS NULL OR x = ANY(%(old)s::uuid[])))), %(pairs)s::jsonb, "
        "COALESCE(%(stored)s, EXISTS (SELECT 1 FROM cmap.job "
        "WHERE kind = 'cut_private_messages' AND state = 'running')), %(removed)s::uuid[] "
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
        "removed = h.removed || EXCLUDED.removed, "
        "held_at = now() "
        "RETURNING 1",
        {"old": old, "pairs": pairs, "stored": stored, "removed": list(removed)},
    ).fetchall()
    # The report's questions wait with it: citing a withdrawn version hides them.
    conn.execute(
        f"WITH r AS MATERIALIZED (SELECT h.title, {_REPORT_KEY.format('h.')}, "
        "ARRAY(SELECT x FROM unnest(h.source_ids || COALESCE(h.rewrite_sources, '{}')) x "
        "WHERE x = ANY(%(old)s::uuid[])) AS old FROM cmap.held_report h "
        "WHERE h.source_ids && %(old)s::uuid[] OR h.rewrite_sources && %(old)s::uuid[]) "
        "UPDATE cmap.open_question q SET source_ids = ARRAY(SELECT DISTINCT x "
        "FROM unnest(q.source_ids || r.old) x) FROM r "
        # One that cites them already is not written again: a rewrite puts its
        # long list into the entity index once more.
        "WHERE q.why = r.title AND (q.source_ids @> r.old) IS NOT TRUE "
        f"AND {_SAME_ENTITIES}",
        {"old": old},
    )
    drop_reports_for_sources(
        conn, old, reason="message_removed" if removed else "private_cut"
    )
    if held and not removed:
        _queue(conn)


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


def _subject(title: str | None) -> str:
    """The subject without its reply marks: "RE: x", "Re: x" and "x" are one."""
    return re.sub(r"^(\s*re\s*:)+\s*", "", title or "", flags=re.IGNORECASE).strip()


def removed_lines(conn: Any, old_ids: list[str], new_id: str | None) -> list[str]:
    """Every line of the versions ``old_ids`` that the cut version ``new_id`` lacks.

    With no ``new_id`` nothing is kept. Raises when a version cannot be read.
    """
    title, said = _said(conn, new_id) if new_id else (None, [])
    # By speaker too: another person saying the same words does not keep them.
    kept = set(said)
    gone: dict[str, None] = {}
    for old_id in old_ids:
        old_title, old_said = _said(conn, old_id)
        if old_title and _subject(old_title) != _subject(title):
            gone[f"Subject: {old_title}"] = None
        for speaker, sentence in old_said:
            if (speaker, sentence) not in kept:
                gone[f"{speaker}: {sentence}"] = None
    return list(gone)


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


# Typing a model changes when it copies: curly quotes, long dashes, emphasis marks.
_TYPED = str.maketrans(
    {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-",
     "*": None, "_": None, "`": None}
)


def _plain(text: str) -> str:
    return " ".join(text.casefold().split())


def _sentence(line: str) -> str:
    """A removed line without its speaker."""
    return _plain(line.split(": ", 1)[-1])


def _repeated(report: str, lines: list[str]) -> bool:
    """Whether the report holds a removed sentence word for word."""
    plain = _plain(report)
    return any(len(one) >= EXACT_CHARS and one in plain for one in map(_sentence, lines))


def _named(report: str, lines: list[str]) -> list[str]:
    """The short removed sentences the report repeats, which name it for a question."""
    plain = _plain(report)
    out: list[str] = []
    for line in lines:
        one = _sentence(line)
        if len(one) >= EXACT_CHARS:
            found = one in plain
        else:
            found = len(one) >= NAMED_CHARS and bool(
                re.search(rf"(?<!\w){re.escape(one)}(?!\w)", plain)
            )
        if found:
            out.append(line)
    return out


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


def _groups(texts: list[str]) -> list[list[int]]:
    """The lines in stretches short enough to read closely; a longer line is alone."""
    out: list[list[int]] = []
    held: list[int] = []
    size = 0
    for number, text in enumerate(texts):
        if held and size + len(text) > PIECE_CHARS:
            out.append(held)
            held, size = [], 0
        held.append(number)
        size += len(text)
    return [*out, held] if held else out


def _questions(texts: list[str], gone: set[int]) -> list[tuple[list[int], list[str]]]:
    """What is shown to the model: the lines still in, and the number of each."""
    out: list[tuple[list[int], list[str]]] = []
    for group in _groups(texts):
        numbers = [n for n in group if n not in gone]
        if len(numbers) == 1 and len(texts[numbers[0]]) > PIECE_CHARS:
            # One long line is read in parts, each under its own number.
            out += [(numbers, [p.replace("\n", " ")]) for p in _pieces(texts[numbers[0]])]
        elif numbers:
            out.append((numbers, [texts[n] for n in numbers]))
    return out


def _headed(report_md: str, lines: list[str]) -> list[str]:
    """``lines`` as the first question sees them: a short one with what heads it.

    A bare name in a list says nothing until its heading does (#2992).
    """
    heads: dict[str, dict[str, None]] = {}
    over = ""
    for row in report_md.split("\n"):
        if _OVER.match(row):
            over = row.strip(" #*:\t\r")
        elif row.strip() and over:
            heads.setdefault(row, {})[over] = None
    return [
        f"{' / '.join(heads[line])}: {line}"
        if line in heads and count_units(_plain(line)) <= HEADED_WORDS
        else line
        for line in lines
    ]


def _times(report: str, line: str) -> int:
    """How often ``report`` repeats the removed sentence of ``line``."""
    return _plain(report).count(_sentence(line))


def _rests_on_deleted(
    cfg: Settings,
    texts: list[str],
    deleted: list[str],
    remaining: Mapping[str, list[str]],
    stored: bool,
    report_md: str = "",
) -> set[int] | None:
    """The places in ``texts`` that rest on a deleted line and on nothing that remains.

    ``remaining`` holds the rebuilt conversation under "" and, under each finding's
    words, what the other sources it cites say. None when a reply cannot be read.
    """
    named = {
        (n, i)
        for n, text in enumerate(texts)
        for i, line in enumerate(deleted)
        if _repeated(text, [line])
    }
    asks = [
        (numbers, shown, stretch)
        for numbers, shown in _questions(texts, set())
        for stretch in _stretches(deleted)
    ]
    if asks:
        with ThreadPoolExecutor(min(PIECE_THREADS, len(asks))) as pool:
            answers = list(
                pool.map(
                    lambda a: _asked(cfg, _headed(report_md, a[1]), a[2], stored, DELETED_PATH), asks
                )
            )
        for (numbers, _, stretch), found in zip(asks, answers, strict=True):
            if found is None:
                return None
            named |= {(numbers[n], deleted.index(stretch[i])) for n, i in found}
    # A sentence this long, word for word, needs no second look.
    sure = [
        line
        for line in deleted
        if count_units(one := _sentence(line)) >= EXACT_WORDS and len(one) >= EXACT_CHARS
    ]
    gone: set[int] = set()
    for n in sorted({n for n, _ in named}):
        stated = [words for words in remaining if words and words in texts[n]]
        # A summary line states no finding: any source the report cites may say it.
        others = dict.fromkeys(
            line for words in ["", *(stated or remaining)] for line in remaining.get(words, [])
        )
        # The whole stretch of deleted lines, not only the one named: a report line
        # can carry two of their facts and be named for one.
        for part in _stretches(deleted):
            if not any(at == n and deleted[i] in part for at, i in named):
                continue
            # The first question often names a line for a signature, a greeting or a
            # shared word, and the next one presumes it was right (#1921).
            if not _repeated(texts[n], sure) and not _confirmed(
                cfg,
                "\n".join(part),
                texts[n],
                stored,
                TELLS_PATH,
                _around(report_md, texts[n], texts[n]),
                TELLS_PLACE_PATH,
                must_answer=True,  # a deleted line: the report waits instead
            ):
                continue
            kept = False
            for stretch in _stretches(list(others)):
                said = _said_still(cfg, part, texts[n], stretch, stored)
                if said is None:
                    return None
                if said:
                    kept = True
                    break
            if not kept:
                gone.add(n)
                break
    return gone


class _NoMoneyError(PrivateTalkError):
    """This month's money is spent: nothing further is asked, and the report stays blank."""


def _around(report_md: str, first: str, last: str) -> str:
    """The heading over the lines ``first`` to ``last`` and the line on each side.

    A confirming question sees them: a name says nothing until a heading or a
    neighbour does (#1921). Lines that stand more than once show every place
    (#2995). Empty when the report does not show them.
    """
    rows = [row for row in report_md.split("\n") if row.strip()]
    places: dict[str, None] = {}
    for start, row in enumerate(rows):
        if row != first or last not in rows[start:]:
            continue
        end = rows.index(last, start)
        over = next((row for row in reversed(rows[:start]) if _OVER.match(row)), "")
        before = rows[start - 1] if start and rows[start - 1] != over else ""
        after = rows[end + 1] if end + 1 < len(rows) else ""
        if after.startswith("#"):
            after = ""
        places["\n".join(row for row in (over, before, after) if row)] = None
    return "\n\n".join(place for place in places if place)


def confirms(
    cfg: Settings, removed: str, line: str, path: Path = CONFIRM_PATH, around: str = ""
) -> tuple[bool | None, float]:
    """Ask once whether the one report ``line`` tells the private fact in ``removed``.

    None when the reply cannot be read.
    """
    head, tail = path.read_text(encoding="utf-8").split("{{removed}}")
    middle, end = tail.split("{{line}}")
    end = end.replace("{{around}}", around or "(nothing)")
    body, usd = _model(cfg, head + removed + middle + line + end)
    try:
        said = parse_json_reply(message_content(body))["tells"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, usd
    return (said if isinstance(said, bool) else None), usd


def _confirmed(
    cfg: Settings,
    removed: str,
    line: str,
    stored: bool,
    path: Path = CONFIRM_PATH,
    around: str = "",
    place: Path = PLACE_PATH,
    must_answer: bool = False,
) -> bool:
    """Whether a named line goes: everything but a clear no, within the money limits.

    ``around`` is what stands around the line in its report. A short line cleared
    on its own is asked once more with it; that second answer can only cut.
    """
    try:
        said = _cached(
            ["confirm", path.read_text(encoding="utf-8"), removed, line],
            stored,
            lambda: confirms(cfg, removed, line, path),
        )
        # The whole line: what stands before a colon counts too.
        if said is False and around and count_units(_plain(line)) <= PLACE_WORDS:
            said = _cached(
                ["confirm", place.read_text(encoding="utf-8"), removed, line, around],
                stored,
                lambda: confirms(cfg, removed, line, place, around),
            )
    except Exception as exc:  # a failed question cuts the line, as before it was asked
        if must_answer or is_billing_refusal(exc) or isinstance(exc, _NoMoneyError):
            raise
        logger.warning("%s: a confirming question failed: %s", KIND, type(exc).__name__)
        return True
    return said is not False


def _judged(
    cfg: Settings,
    heads: list[str],
    body: list[str],
    lines: list[str],
    stored: bool,
    deleted: Sequence[str] = (),
    remaining: Mapping[str, list[str]] | None = None,
    whole: frozenset[str] = frozenset(),
    why: list[str] | None = None,
    report_md: str = "",
) -> list[str] | None:
    """The lines to leave out so the report may come back; None when it may not.

    ``heads`` (title and summary) cannot be left out. ``whole`` are the ``lines``
    of sources closed as private: a report line named with one goes without a
    second question, which asks only about private talk and would keep what a
    paper left out whole says about the company (Q126). A repeat of fewer than
    ``EXACT_WORDS`` words or ``EXACT_CHARS`` characters from any other source
    only names the line, and the question written for repeats decides it.
    ``report_md`` is the held text, for what stands around a line asked about.
    """
    texts = [*heads, *body]
    short = [
        line for line in lines
        if line not in whole
        and (count_units(one := _sentence(line)) < EXACT_WORDS or len(one) < EXACT_CHARS)
    ]
    sure = [line for line in lines if line not in set(short)]
    # A removed sentence word for word needs no model to say so.
    bad = {n for n, text in enumerate(texts) if _repeated(text, sure)}
    if any(n < len(heads) for n in bad):
        return _blank(why, "title")
    named = [
        (n, line, text, REPEAT_PATH)
        for n, text in enumerate(texts)
        if n not in bad
        for line in _named(text, short)
    ]
    asks = [
        (numbers, shown, stretch)
        for numbers, shown in _questions(texts, bad)
        for stretch in _stretches(lines)
    ]
    if asks or named:
        with ThreadPoolExecutor(PIECE_THREADS) as pool:
            answers = list(
                pool.map(
                    lambda a: _asked(
                        cfg,
                        _headed(report_md, a[1]),
                        a[2],
                        stored,
                        look=whole.isdisjoint(a[2]),
                    ),
                    asks,
                )
            )
            for (numbers, shown, stretch), found in zip(asks, answers, strict=True):
                if found is None:
                    return _blank(why, "unreadable")
                named += [(numbers[n], stretch[r], shown[n], CONFIRM_PATH) for n, r in found]
            # Asked again, one line and one removed line: the first question often
            # names a line that only shares its business (#1921).
            told = pool.map(
                lambda one: one[1] in whole
                or _confirmed(
                    cfg,
                    one[1],
                    one[2],
                    stored,
                    one[3],
                    _around(report_md, texts[one[0]], texts[one[0]]),
                ),
                named,
            )
            bad |= {one[0] for one, goes in zip(named, told, strict=True) if goes}
    if any(n < len(heads) for n in bad):
        return _blank(why, "title")
    # A removed sentence that runs over two of the lines left.
    left = [t for n, t in enumerate(texts) if n not in bad and t.strip()]
    if _repeated("\n".join(left), sure):
        return _blank(why, "joined")
    for first, second in pairwise(left):
        both = f"{first}\n{second}"
        for line in _named(both, short):
            # One inside either line was asked about above, unless another runs over both.
            if _times(both, line) <= _times(first, line) + _times(second, line):
                continue
            around = _around(report_md, first, second)
            if _confirmed(cfg, line, both, stored, REPEAT_PATH, around):
                return _blank(why, "joined")
    if deleted:
        more = _rests_on_deleted(cfg, texts, list(deleted), remaining or {}, stored, report_md)
        if more is None:
            return _blank(why, "unreadable")
        bad |= more
        if any(n < len(heads) for n in bad):
            return _blank(why, "title")
    return [texts[n] for n in sorted(bad)]


def _blank(why: list[str] | None, word: str) -> list[str] | None:
    """Note in ``why`` the one word for why the report may not come back."""
    if why is not None:
        why.append(word)
    return None


def _stretches(lines: list[str]) -> list[list[str]]:
    """The removed lines, as many at a time as one question takes."""
    out: list[list[str]] = []
    held: list[str] = []
    size = 0
    for line in lines:
        if held and size + len(line) > LINE_CHARS:
            out.append(held)
            held, size = [], 0
        held.append(line)
        size += len(line)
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


def _numbered(texts: list[str]) -> str:
    return "".join(f"[{n}] {text}\n" for n, text in enumerate(texts, 1))


def _quoted(quote: Any, text: str) -> bool:
    """Whether ``text`` really holds ``quote``, however either one is typed."""
    if not isinstance(quote, str):
        return False
    said = _plain(quote.translate(_TYPED)).strip(" .,;:!?\"'()")
    return bool(said) and said in _plain(text.translate(_TYPED))


def _model(cfg: Settings, prompt: str) -> tuple[dict[str, Any], float]:
    """One question to the private-talk seat: the reply and what it cost."""
    body = stage_chat(
        SEAT,
        [{"role": "user", "content": prompt}],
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
    return body, EST_USD if cost is None else cost


def names(
    cfg: Settings, report: list[str], lines: list[str], path: Path = PROMPT_PATH
) -> tuple[list[tuple[int, int]] | None, float]:
    """Ask once which report lines say a removed line.

    Returns pairs of places: the line in ``report``, the removed line in ``lines``.
    A line is named only with the words quoted from the removed line and
    the words quoted from the report line that repeat them; without both, really
    there, it stays. Neither quote is logged or stored. None when the reply cannot
    be read or names a line that was not shown.
    """
    template = path.read_text(encoding="utf-8")
    before, after = template.split("{{lines}}")
    middle, end = after.split("{{report}}")
    body, usd = _model(cfg, before + _numbered(lines) + middle + _numbered(report) + end)
    quoted = "deleted" if path == DELETED_PATH else "private"
    try:
        found: set[tuple[int, int]] = set()
        for one in parse_json_reply(message_content(body))["found"]:
            line, removed = int(one["line"]), int(one["removed"])
            if not (1 <= line <= len(report) and 1 <= removed <= len(lines)):
                return None, usd
            told, repeats = one.get(quoted), one.get("repeats")
            if _quoted(told, lines[removed - 1]) and _quoted(repeats, report[line - 1]):
                found.add((line - 1, removed - 1))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, usd
    return sorted(found), usd


def _sha(parts: list[str]) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def _cached(parts: list[str], stored: bool, ask: Callable[[], tuple[Any, float]]) -> Any:
    """``ask``'s answer, kept under a hash of the question, within the money limits.

    Raises when no money is left.
    """
    sha = _sha(parts)
    with get_pool().connection() as conn:
        kept = conn.execute(
            "SELECT marks->'found' FROM cmap.private_check "
            "WHERE question_sha256 = %s AND rule = %s",
            (sha, RULE),
        ).fetchone()
        if kept is not None:
            return kept[0]
        if not _money_left(conn, stored):
            raise _NoMoneyError("this month's money is spent")
    found, usd = ask()
    with get_pool().connection() as conn:
        conn.execute(
            "INSERT INTO cmap.private_check (question_sha256, rule, marks, usd, stored) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (sha, RULE, Json({"found": found}), usd, stored),
        )
    return found


def _twice(ask: Callable[[], tuple[Any, float]]) -> Callable[[], tuple[Any, float]]:
    """``ask``, once more when the reply cannot be read."""

    def run() -> tuple[Any, float]:
        found, usd = ask()
        if found is None:
            found, more = ask()
            usd += more
        return found, usd

    return run


def _asked(
    cfg: Settings,
    report: list[str],
    lines: list[str],
    stored: bool,
    path: Path = PROMPT_PATH,
    look: bool = True,
) -> list[tuple[int, int]] | None:
    """``names``, within the money limits; a decision model looks first at private lines.

    No ``look`` at lines of a source closed as private: all it says is removed,
    not only what is about a person, and nothing asks a second time (Q126).
    """
    # "pairs" is the shape of the answer: one saved as line numbers alone is
    # not read, and code from before this reads none saved since.
    parts = ["pairs", path.read_text(encoding="utf-8"), _numbered(lines), _numbered(report)]
    if path != PROMPT_PATH:  # the look was not tested on the deleted-mail question
        return _cached(parts, stored, _twice(lambda: names(cfg, report, lines, path)))
    if not look:
        if first_look.cleared(_sha(parts)):  # before the source was closed
            parts.append("closed")
        return _cached(parts, stored, lambda: names(cfg, report, lines, path))
    none: list[tuple[int, int]] | None = []
    return _cached(
        parts,
        stored,
        lambda: first_look.read(
            cfg,
            first_look.REPORT,
            first_look.report_text(lines, report),
            first_look.ABOUT_REPORT,
            _sha(parts),
            none,
            lambda: names(cfg, report, lines, path),
        ),
    )


def says_still(
    cfg: Settings, deleted: list[str], line: str, remaining: list[str]
) -> tuple[bool | None, float]:
    """Ask once whether ``remaining`` still tells what ``line`` takes from ``deleted``.

    Yes only with words quoted from ``remaining``. None when the reply cannot be
    read.
    """
    head, tail = ELSEWHERE_PATH.read_text(encoding="utf-8").split("{{deleted}}")
    middle, tail = tail.split("{{report}}")
    third, end = tail.split("{{remaining}}")
    body, usd = _model(
        cfg, head + "\n".join(deleted) + middle + line + third + "\n".join(remaining) + end
    )
    try:
        reply = parse_json_reply(message_content(body))
        said = reply["said"]
        if not isinstance(said, bool):
            return None, usd
        return said and any(_quoted(reply.get("quote"), t) for t in remaining), usd
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, usd


def _said_still(
    cfg: Settings, deleted: list[str], line: str, remaining: list[str], stored: bool
) -> bool | None:
    """``says_still``, within the money limits."""
    return _cached(
        [ELSEWHERE_PATH.read_text(encoding="utf-8"), _numbered(deleted), line, *remaining],
        stored,
        _twice(lambda: says_still(cfg, deleted, line, remaining)),
    )


def _remaining(
    conn: Any, community_id: str, final: Mapping[str, str], rebuilt: list[str]
) -> dict[str, list[str]]:
    """What still says things: ``rebuilt`` conversations, and each finding's other sources."""
    out: dict[str, list[str]] = {"": []}
    for target in rebuilt:
        _, said = _said(conn, target)
        out[""] += [f"{who}: {text}" for who, text in said]
    findings = conn.execute(
        "SELECT findings FROM cmap.held_report WHERE community_id = %s", (community_id,)
    ).fetchone()[0]
    for finding in findings or []:
        if not (isinstance(finding, dict) and finding.get("text")):
            continue
        cited = sorted({final.get(str(s), str(s)) for s in finding.get("source_ids") or []})
        rows = conn.execute(
            "SELECT c.text FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
            "WHERE s.id = ANY(%s::uuid[]) AND NOT s.id = ANY(%s::uuid[]) "
            "AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace' "
            "ORDER BY c.source_id, c.ordinal",
            (cited, rebuilt),
        ).fetchall()
        out.setdefault(str(finding["text"]), []).extend(
            line.strip() for (text,) in rows for line in text.split("\n") if line.strip()
        )
    return out


def _texts(conn: Any, community_id: str) -> tuple[list[str], list[str]]:
    """Everything that would be shown again: the title and summary, then the lines."""
    from brain.intake.report_check import split_report  # noqa: PLC0415  (it imports this)

    title, report_md, findings = conn.execute(
        "SELECT title, report_md, findings FROM cmap.held_report WHERE community_id = %s",
        (community_id,),
    ).fetchone()
    questions = conn.execute(_ASKED, (community_id,)).fetchall()
    heads, lines = split_report(str(report_md))
    said = [str((f or {}).get("text") or "") for f in findings or [] if isinstance(f, dict)]
    # A finding or question no line shows is asked about as a line of its own.
    shown = "\n".join([*heads, *lines])
    lines += [t for t in [*said, *(r[0] for r in questions)] if t and t not in shown]
    return [t for t in (str(title or ""), *heads) if t.strip()], lines


def _put_back(
    conn: Any,
    community_id: str,
    replaced: Mapping[str, str],
    asked_closed: set[str],
    gone: list[str],
    lost: set[str] | frozenset[str] = frozenset(),
) -> bool:
    """Show the held text again, citing the cut versions; False if it may not be.

    The ``gone`` lines are left out, and a question among them stays hidden. The
    ``lost`` sources, of conversations with no message left, are no longer cited.

    Not when a source was withdrawn or closed for another reason meanwhile.
    """
    from brain.intake import report_check  # noqa: PLC0415  (it imports this module)
    from brain.intake.mail_copies import keep_replaced_reports  # noqa: PLC0415

    if gone:
        report_md, findings = conn.execute(
            "SELECT report_md, findings FROM cmap.held_report WHERE community_id = %s",
            (community_id,),
        ).fetchone()
        text, kept = report_check.without(report_md, findings, gone)
        conn.execute(
            "UPDATE cmap.held_report SET report_md = %s, findings = %s "
            "WHERE community_id = %s",
            (text, Json(kept), community_id),
        )
    source_ids, closed = conn.execute(
        "SELECT source_ids::text[], closed::text[] FROM cmap.held_report "
        "WHERE community_id = %s",
        (community_id,),
    ).fetchone()
    final = _final(replaced)
    lineage = {final.get(source_id, source_id) for source_id in source_ids} - lost
    if not lineage:
        return False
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
        "AND c.content_hash IS NULL RETURNING md5(h.entity_ids::text)::uuid, h.title",
        (sorted(asked_closed & lineage) or None, community_id),
    ).fetchone()
    if restored is None:
        return False
    list_key, title = restored
    keep_replaced_reports(conn, final, only=community_id)
    if lost:
        _uncite(conn, community_id, lost)
    # No translation comes back: only the English text was asked about.
    conn.execute(
        "DELETE FROM cmap.translation WHERE kind = 'community' AND ref_id = %s",
        (community_id,),
    )
    hidden = [report_check.asked_in(line) for line in gone]
    for old, new in final.items():
        conn.execute(
            "UPDATE cmap.open_question q SET source_ids = array_replace(source_ids, %s::uuid, "
            f"%s::uuid) WHERE why = %s AND {QUESTION_KEY} = %s AND %s::uuid = ANY(source_ids) "
            "AND NOT question = ANY(%s)",
            (old, new, title, list_key, old, hidden),
        )
    for one in sorted(lost):
        # A question nothing else backs stays hidden.
        conn.execute(
            "UPDATE cmap.open_question q SET source_ids = array_remove(source_ids, %s::uuid) "
            f"WHERE why = %s AND {QUESTION_KEY} = %s AND %s::uuid = ANY(source_ids) "
            "AND cardinality(array_remove(source_ids, %s::uuid)) > 0 "
            "AND NOT question = ANY(%s)",
            (one, title, list_key, one, one, hidden),
        )
    if gone:
        report_check.dismiss_questions(conn, gone)
    return True


def _uncite(conn: Any, community_id: str, lost: set[str] | frozenset[str]) -> None:
    """Stop citing the ``lost`` sources; an erasure of one still finds the report."""
    findings = conn.execute(
        "SELECT findings FROM cmap.community WHERE id = %s", (community_id,)
    ).fetchone()[0]
    kept = []
    for finding in findings or []:
        if isinstance(finding, dict) and finding.get("source_ids"):
            left = [s for s in finding["source_ids"] if str(s) not in lost]
            if not left:
                continue
            finding = {**finding, "source_ids": left}
        kept.append(finding)
    conn.execute(
        "UPDATE cmap.community SET findings = %(findings)s, "
        "source_ids = ARRAY(SELECT x FROM unnest(source_ids) x "
        "WHERE NOT x = ANY(%(lost)s::uuid[])), "
        "rewrite_sources = ARRAY(SELECT DISTINCT x FROM unnest("
        "COALESCE(rewrite_sources, '{}') || %(lost)s::uuid[]) x) "
        "WHERE id = %(id)s",
        {"findings": Json(kept), "lost": sorted(lost), "id": community_id},
    )


_HELD_SQL = (
    "SELECT replaced, content_hash, md5(report_md), source_ids::text[], "
    "rewrite_sources::text[], stored, removed::text[] "
    "FROM cmap.held_report WHERE community_id = %s"
)


# The versions a held report ``h`` still waits for, of conversations with a
# message left (one with none is asked about by the check).
_MISSING = (
    "FROM unnest(h.removed) r JOIN cmap.source s ON s.id = r "
    "WHERE h.replaced->>r::text = r::text AND EXISTS (SELECT 1 FROM cmap.intake_item i "
    "WHERE i.origin = s.origin AND i.thread_key = s.external_ref "
    "AND i.retracted_at IS NULL)"
)
# A held report ``h`` the repair run writes instead (#520): after 30 minutes it
# still waits, every version it waits for is of a closed or withdrawn source, and
# nothing is queued to read any of those conversations. One with a version on its
# way is left, so that it is not paid for twice.
LEFT_TO_REPAIR = (
    "(h.held_at < now() - interval '30 minutes' "
    f"AND EXISTS (SELECT 1 {_MISSING}) "
    f"AND NOT EXISTS (SELECT 1 {_MISSING} AND ("
    "s.visibility_scope = 'workspace' AND s.retracted_at IS NULL OR EXISTS ("
    "SELECT 1 FROM cmap.job j WHERE j.kind = 'intake_ingest' "
    "AND (j.state = 'running' OR j.state = 'queued' "
    "AND j.run_after <= now() + interval '30 minutes') "
    "AND j.payload->>'origin' = s.origin "
    "AND starts_with(s.external_ref, j.payload->>'thread_prefix')) "
    # Changed or not yet judged: the hourly sweep reads it without its own job.
    "OR EXISTS (SELECT 1 FROM cmap.intake_thread t WHERE t.origin = s.origin "
    "AND t.thread_key = s.external_ref "
    "AND (t.verdict = 'pending' OR t.updated_at > t.ingested_at)))))"
)


def _check(cfg: Settings, community_id: str) -> str:
    with get_pool().connection() as conn:
        # A build or repair that wrote the row since has made the held text moot:
        # it could not be put back, so nothing is asked about it.
        if conn.execute(
            "DELETE FROM cmap.held_report h USING cmap.community c WHERE c.id = h.community_id "
            "AND h.community_id = %s AND c.content_hash IS NOT NULL RETURNING 1",
            (community_id,),
        ).fetchone():
            return "gone"
        row = conn.execute(_HELD_SQL, (community_id,)).fetchone()
    if row is None:
        return "gone"
    replaced, content_hash, text_hash, source_ids, rewrite, stored, removed = row
    removed = set(removed)
    final = _final(replaced)
    rests_on = set(source_ids) | set(rewrite or [])
    # Each cut conversation the report used, by its last version.
    targets = {new for old, new in final.items() if old in rests_on}
    # A version went with a deleted message and nothing has taken its place yet.
    emptied: set[str] = set()
    if targets & removed:
        with get_pool().connection() as conn:
            emptied = _emptied(conn, sorted(targets & removed))
    if targets & removed - emptied:
        return "waiting_rebuild"
    lost = emptied | {old for old, new in final.items() if new in emptied}
    # Nothing is left of what it read: there is nothing to ask.
    alone = bool(lost) and {final.get(s, s) for s in source_ids} <= lost
    closed: set[str] = set()
    why: list[str] = []
    try:
        lines: dict[str, None] = {}
        deleted: dict[str, None] = {}
        remaining: dict[str, list[str]] = {}
        whole: set[str] = set()  # the lines of sources closed as private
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
            comparisons: dict[tuple[bool, str], list[str]] = {}
            for old, new in replaced.items():
                # A private cut stays one when the rest of the conversation is deleted:
                # its lines go whatever else repeats them.
                if final[old] in targets and old != new and (
                    final[old] not in emptied or old not in removed
                ):
                    comparisons.setdefault((old in removed, new), []).append(old)
            rebuilt: set[str] = set()
            for (mail, new), old_ids in sorted(comparisons.items()):
                asked = deleted if mail else lines
                asked.update(dict.fromkeys(removed_lines(conn, sorted(old_ids), new)))
                if mail:
                    rebuilt |= {final[old] for old in old_ids}
            if lost and not alone:
                deleted.update(dict.fromkeys(removed_lines(conn, sorted(lost), None)))
            if deleted:
                remaining = _remaining(conn, community_id, final, sorted(rebuilt))
            for target in sorted(closed):
                private = _private_lines(conn, target)
                whole.update(private)
                lines.update(dict.fromkeys(private))
            heads, body = _texts(conn, community_id)
            written = conn.execute(
                "SELECT report_md, findings FROM cmap.held_report WHERE community_id = %s",
                (community_id,),
            ).fetchone()
        # No connection is held while the model answers: the job pool is shared.
        gone = (
            _judged(
                cfg,
                heads,
                body,
                list(lines),
                stored,
                list(deleted),
                remaining,
                frozenset(whole),
                why,
                str(written[0]) if written else "",
            )
            if targets and not alone
            else None
        )
        if gone is not None and lost:
            resting = _resting_alone(
                written[1] if written else None, final, lost, heads, body
            )
            if resting is None:
                why.append("title")
                gone = None
            else:
                gone = [*gone, *(line for line in resting if line not in gone)]
    except Exception as exc:  # a failed check blanks, as the withdrawal would
        if is_billing_refusal(exc):  # it stays off view and is asked later
            raise
        # The type only: the message could quote a line.
        logger.warning("%s: a check failed: %s", KIND, type(exc).__name__)
        why.append("money" if isinstance(exc, _NoMoneyError) else "error")
        gone = None
    # After a deletion that is not an answer: a later run asks again.
    if gone is None and removed & set(final) and why and why[0] in ("money", "error"):
        logger.info("%s: %s goes on waiting: %s", KIND, community_id, why[0])
        # Counted apart in the job's report, so a lasting fault is seen.
        return "waiting_money" if why[0] == "money" else "waiting_answer"
    with get_pool().connection() as conn:
        held = conn.execute(_HELD_SQL + " FOR UPDATE", (community_id,)).fetchone()
        if held is None:
            return "gone"
        # Cut again, or another text held, while we asked: the next run asks anew.
        if held[:3] != (replaced, content_hash, text_hash):
            return "again"
        put_back = gone is not None and _put_back(
            conn, community_id, replaced, closed, gone, lost
        )
        conn.execute("DELETE FROM cmap.held_report WHERE community_id = %s", (community_id,))
    if not put_back:
        reason = why[0] if why else "nothing" if not targets else "source"
        logger.info("%s: %s stays blank: %s", KIND, community_id, reason)
        return "blank"
    if gone:
        logger.info("%s: %d lines left out", KIND, len(gone))
        return "cut"
    return "kept"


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
