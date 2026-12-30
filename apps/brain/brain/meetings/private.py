"""Take private talk out of a Teams call, then let Oracle read what is left.

Albert, 2026-12-24 (Q115): a call that is mostly private is left out whole, and
the private parts of the others are removed. The rest is used like email: Oracle
may use it in answers, and nobody can open it (``mail_privacy``). Whole sentences
are deleted and nothing is rewritten. A call with any part unjudged is not read.
The limit comes from evals/bakeoffs/2026-12-24-meeting-private-talk.md.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from brain import storage as storage_mod
from brain.config import Settings
from brain.db import get_pool, insert_job
from brain.intake.retract import retract_or_delete_source_data
from brain.llm import message_content
from brain.meetings.pending import pending_order
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.text_util import split_sentences

logger = logging.getLogger(__name__)

ORIGIN = "teams_meeting"
# A call with at least this share of private words is left out whole.
MOSTLY_PRIVATE = 0.11
LINES_PER_CALL = 40
CONTEXT_LINES = 6
THREADS = 8
MAX_READ_PER_RUN = 10
LEFT_OUT = "Left out: too much private talk"
SAME_TEXT = "Left out: the same text as another meeting"
PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "meeting_private.md"
EASTERN = ZoneInfo("America/New_York")
_SPEAKER = re.compile(r"^([^:]{2,60}): (.*)$", re.S)

# Passed evals/bakeoffs/2026-12-24-meeting-private-talk.md. The seat on POP Admin
# chooses; a model joins this list only after the same test.
TESTED_MODELS = frozenset({"muse-ember-1.1"})

# Takes the filled prompt and returns the reply text.
Ask = Callable[[str], str]


class PrivateTalkError(RuntimeError):
    """A part of the call could not be judged."""


def _stretches(reply: str) -> list[tuple[int, int]]:
    """The marked stretches; anything but the wanted JSON is an error."""
    try:
        result = json.loads(reply)
    except (ValueError, TypeError) as exc:
        raise PrivateTalkError("the private-talk check gave no usable reply") from exc
    if not isinstance(result, dict) or not isinstance(result.get("private"), list):
        raise PrivateTalkError("expected a list of private stretches")
    found = []
    for item in result["private"]:
        if not isinstance(item, dict):
            raise PrivateTalkError("expected a private stretch")
        first, last = item.get("first"), item.get("last")
        if type(first) is not int or type(last) is not int or first > last:
            raise PrivateTalkError("invalid private line numbers")
        found.append((first, last))
    return found


def drop_private(text: str, ask: Ask) -> tuple[str, float]:
    """``text`` without its private sentences, and the share of words removed."""
    turns: list[tuple[str, list[int]]] = []
    lines: list[str] = []
    speakers: list[str] = []
    for turn in text.split("\n"):
        match = _SPEAKER.match(turn)
        speaker, said = match.groups() if match else ("", turn)
        sentences = split_sentences(said)
        turns.append((speaker, list(range(len(lines), len(lines) + len(sentences)))))
        lines += sentences
        speakers += [speaker] * len(sentences)
    names = {name: f"Speaker {n}" for n, name in enumerate(dict.fromkeys(speakers), 1)}
    prompt = PROMPT_PATH.read_text(encoding="utf-8")

    def judge(start: int) -> set[int]:
        end = min(start + LINES_PER_CALL, len(lines))
        shown = range(max(0, start - CONTEXT_LINES), min(len(lines), end + CONTEXT_LINES))
        data = "\n".join(f"[{i}] {names[speakers[i]]}: {lines[i]}" for i in shown)
        reply = ask(
            prompt.replace("{{first}}", str(start))
            .replace("{{last}}", str(end - 1))
            .replace("{{lines}}", data)
        )
        marked: set[int] = set()
        for first, last in _stretches(reply):
            if first < shown.start or last >= shown.stop:
                raise PrivateTalkError("private stretch outside the lines shown")
            # A stretch can run on into the context: another call judges those lines.
            marked.update(range(max(first, start), min(last + 1, end)))
        return marked

    private: set[int] = set()
    with ThreadPoolExecutor(THREADS) as pool:
        for found in pool.map(judge, range(0, len(lines), LINES_PER_CALL)):
            private |= found
    words = [len(line.split()) for line in lines]
    share = sum(words[i] for i in private) / max(1, sum(words))
    kept = [(speaker, [lines[i] for i in ids if i not in private]) for speaker, ids in turns]
    left = "\n".join(
        (f"{speaker}: " if speaker else "") + " ".join(said) for speaker, said in kept if said
    )
    return left, share


def _asker(cfg: Settings) -> Ask:
    def ask(prompt: str) -> str:
        body = stage_chat(
            "private_talk",
            [{"role": "user", "content": prompt}],
            cfg,
            tested_models=TESTED_MODELS,
            max_tokens=6000,
            reasoning={"effort": "low"},
            response_format={"type": "json_object"},
            timeout=120.0,
            error_cls=PrivateTalkError,
            label="meeting private talk",
            parse=_stretches,
        )
        return message_content(body)

    return ask


def _read(
    conn: Any, row_id: Any, text: str, meeting_at: datetime | None, old_id: str | None
) -> bool:
    """Hand one filtered call to Oracle as a source nobody can open.

    ``old_id`` is the unfiltered copy an admin once added by hand. The new source
    keeps its marks and who added it, and the old one is withdrawn, not deleted.
    """
    source_id = str(uuid.uuid4())
    path = f"cmap/{source_id}/meeting.txt"
    data = text.encode("utf-8")
    added = conn.execute(
        "INSERT INTO cmap.source (id, kind, title, original_filename, storage_path, sha256, "
        "bytes, effective_date, date_origin, origin, external_ref, read_state) "
        "VALUES (%s, 'transcript', 'Teams meeting', 'meeting.txt', %s, %s, %s, %s, %s, %s, %s, "
        "'queued') ON CONFLICT (sha256) DO NOTHING RETURNING id",
        (
            source_id,
            path,
            hashlib.sha256(data).hexdigest(),
            len(data),
            meeting_at.astimezone(EASTERN).date() if meeting_at else None,
            "message_record" if meeting_at else None,
            ORIGIN,
            str(row_id),
        ),
    ).fetchone()
    if added is None:
        return False
    storage_mod.get_storage().upload(path, data, "text/plain")
    conn.execute(
        "UPDATE cmap.transcript_candidate SET state = 'ingested', source_id = %s WHERE id = %s",
        (source_id, row_id),
    )
    if old_id:
        conn.execute(
            "UPDATE cmap.source new SET source_role = old.source_role, "
            "authority_tier = old.authority_tier, department_hint = old.department_hint, "
            "uploaded_by = old.uploaded_by, effective_date = old.effective_date, "
            "date_origin = old.date_origin FROM cmap.source old "
            "WHERE new.id = %s AND old.id = %s",
            (source_id, old_id),
        )
        # No replaced_by: descriptions and reports written from the private talk go now.
        retract_or_delete_source_data(conn, [old_id])
    insert_job(conn, "read_source", {"source_id": source_id})
    return True


def read_pending(cfg: Settings) -> dict[str, int]:
    """Filter each cleaned call once, then read it or leave it out."""
    counts = {"read": 0, "left_out": 0, "read_failed": 0}
    if not stage_model(cfg, "private_talk"):
        return counts
    pool = get_pool(cfg)
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT id, cleaned_text, meeting_at, source_id::text FROM cmap.transcript_candidate "
            "WHERE state = 'new' AND cleaned_text IS NOT NULL "
            + pending_order("private_tried_at"),
            (MAX_READ_PER_RUN // 2, MAX_READ_PER_RUN),
        ).fetchall()
    ask = _asker(cfg)
    for row_id, cleaned, meeting_at, old_id in rows:
        text = ""
        share: float | None = None
        error: str | None = None
        try:
            text, share = drop_private(cleaned, ask)
        except Exception as exc:  # one bad call must not stop the rest
            error = str(exc)[:500]
            logger.warning("meeting transcript %s not checked: %s", row_id, error)
        with pool.connection() as conn:
            # Only a call nobody has settled meanwhile.
            current = conn.execute(
                "UPDATE cmap.transcript_candidate SET private_share = %s, private_error = %s, "
                "private_tried_at = now(), updated_at = now() WHERE id = %s AND state = 'new' "
                "RETURNING id",
                (share, error, row_id),
            ).fetchone()
            if current is None:
                continue
            if share is None:
                counts["read_failed"] += 1
            else:
                too_private = share >= MOSTLY_PRIVATE or not text
                if not too_private and _read(conn, row_id, text, meeting_at, old_id):
                    counts["read"] += 1
                else:
                    conn.execute(
                        "UPDATE cmap.transcript_candidate SET state = 'skipped', error = %s "
                        "WHERE id = %s",
                        (LEFT_OUT if too_private else SAME_TEXT, row_id),
                    )
                    if old_id and too_private:
                        retract_or_delete_source_data(conn, [old_id])
                    counts["left_out"] += 1
            conn.commit()
    return counts
