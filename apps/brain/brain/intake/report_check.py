"""Keep private talk and one person's pay out of report text (Q126, Q157, #1921).

Report text is read line by line with the question that guards new messages
(``prompts/private_messages.md``), and a line that speaks of money is also asked
the pay question that guards files. A line that fails is left out; a title or
summary that fails means the report cannot stand. No line is ever logged.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from psycopg.types.json import Json

from brain.config import get_settings
from brain.db import get_pool
from brain.intake import private_papers, private_reports, private_talk
from brain.seats import stage_model

logger = logging.getLogger(__name__)

ORIGIN = "report"
STORED_THREADS = 4  # stored reports at a time
EST_PAY_USD = 0.0001  # one money line, for the count only
# Beside these a line can state one person's pay without any pay word.
_AMOUNT = re.compile(r"[$¥€£]\s?\d|\d[\d,.]*\s?(?:USD\b|dollars?\b|元)", re.IGNORECASE)


# The file check's own words for pay and for what a freelancer charges (Q157).
_PAY_OR_BILL = {
    kind: private_papers.PAY_CRITERIA.get(kind) or private_papers.CRITERIA[kind]
    for kind in (private_papers.PAY, "person_work_bill", private_papers.BUSINESS)
}
# A report line about a sample or mold fee often names who quoted or collects it.
_PAY_OR_BILL["person_work_bill"] += (
    " Not what a factory or supplier charges for a sample, mold or tooling."
)
_PAY_OR_BILL[private_papers.BUSINESS] += (
    " Also no: factory sample fees, mold and tooling costs, invoices, expenses and royalties "
    "the company pays a factory or supplier, also when a person quotes or collects "
    "that money."
)


def _speaks_of_money(text: str) -> bool:
    return bool(private_papers.PAY_CUE.search(text) or _AMOUNT.search(text))


def _turns(texts: list[str]) -> list[dict[str, Any]]:
    return [
        {"speaker": "Report", "text": text, "timestamp": "", "n": n}
        for n, text in enumerate(texts)
    ]


def _pay(text: str) -> bool:
    if private_papers.SSN.search(text):
        return True
    if not _speaks_of_money(text):
        return False
    try:
        choice = private_papers._ask(text, _PAY_OR_BILL)
    except private_papers.PrivateCheckUnavailableError:
        return True  # unsure: the line is left out
    return choice != private_papers.BUSINESS


def private_texts(texts: list[str], *, stored: bool = False) -> set[int] | None:
    """Which of ``texts`` may not be kept; None when they could not be asked.

    ``stored`` counts the cost with what was already stored, not the month's.
    No database connection is held while a model is asked.
    """
    cfg = get_settings()
    if not stage_model(cfg, private_talk.SEAT):
        logger.warning("report check: no model is set")
        return None
    turns = _turns(texts)
    asked = private_talk.questions(turns, ORIGIN)
    with get_pool().connection() as conn:
        answers = private_talk.kept_answers(conn, asked)
        missing = [q for q in asked if q.sha not in answers]
        if missing and not private_reports._money_left(conn, stored):
            return None
    fresh: dict[str, tuple[private_talk.Marks, float]] = {}
    for question in missing:
        try:
            fresh[question.sha] = private_talk._ask(cfg, question)
            answers[question.sha] = fresh[question.sha][0]
        except private_talk.UnusableReplyError:
            answers[question.sha] = dict.fromkeys(
                range(question.first, question.last + 1), "unanswered"
            )
        except private_talk.PrivateTalkError as exc:
            logger.warning("report check failed: %s", exc)
            return None
    if fresh:
        with get_pool().connection() as conn:
            for sha, (marks, usd) in fresh.items():
                private_talk._keep(conn, sha, marks, usd, stored=stored)
    left = {t["n"]: t["text"] for t in private_talk.cut(turns, asked, answers).turns}
    bad = {n for n, text in enumerate(texts) if re.search(r"\w", text) and left.get(n) != text}
    # ``cut`` returns nothing at all when nothing is left, so unmarked text is in ``bad``.
    return bad | {n for n, text in enumerate(texts) if n not in bad and _pay(text)}


STANDIN_RULE = "standin"  # in cmap.private_check: a recorded decision that passed


def _passage_key(texts: list[str]) -> str:
    """One passage by the rules' wording and its own lines, whatever stands beside it."""
    asked = private_talk.questions(_turns(texts), ORIGIN)
    screens = (private_papers.SSN, private_papers.PAY_CUE, _AMOUNT)
    pay_rules = (private_papers.QUESTION, _PAY_OR_BILL, [(p.pattern, p.flags) for p in screens])
    words = "".join(q.sha for q in asked) + json.dumps(pay_rules, sort_keys=True)
    return hashlib.sha256(words.encode("utf-8")).hexdigest()


def passed_before(passages: list[list[str]]) -> list[bool]:
    """Which passages passed already, from what is kept: no model is asked."""
    keys = [_passage_key(passage) for passage in passages]
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT question_sha256 FROM cmap.private_check WHERE question_sha256 = ANY(%s)",
            (keys,),
        ).fetchall()
    kept = {row[0] for row in rows}
    return [key in kept for key in keys]


def read_passages(passages: list[list[str]]) -> list[bool] | None:
    """Which passages may be kept, keeping each that passes; None when not asked.

    One that fails is not kept: it stays unread and is asked again.
    """
    bad = private_texts([text for passage in passages for text in passage])
    if bad is None:
        return None
    answers, start = [], 0
    for passage in passages:
        answers.append(not bad.intersection(range(start, start + len(passage))))
        start += len(passage)
    with get_pool().connection() as conn:
        for passage, ok in zip(passages, answers, strict=True):
            if ok:
                conn.execute(
                    "INSERT INTO cmap.private_check (question_sha256, rule, marks) "
                    "VALUES (%s, %s, '{}'::jsonb) ON CONFLICT DO NOTHING",
                    (_passage_key(passage), STANDIN_RULE),
                )
    return answers


class CheckUnavailableError(RuntimeError):
    """The check cannot be asked now, so a build writes nothing more (#1921)."""

    http_status = 402  # the worker waits for it as for money: no try is used


def can_ask() -> bool:
    """One small question nothing kept can answer, asked like any other."""
    return private_texts([f"Check {uuid.uuid4().hex}"]) is not None


def scrub(report: dict[str, Any], *, stored: bool = False) -> bool | None:
    """Leave failing lines out of a report being written.

    True: what is left may be stored. False: its title or summary fails, so it
    cannot stand. None: it could not be asked.
    """
    heads = [str(report.get(k) or "") for k in ("title", "title_en", "summary", "summary_en")]
    findings = [str(f.get("text") or "") for f in report["findings"]]
    opened = [str(q) for q in report["open_questions"]]
    bad = private_texts([*heads, *findings, *opened], stored=stored)
    if bad is None:
        return None
    if any(n < len(heads) for n in bad):
        return False
    start = len(heads)
    report["findings"] = [f for n, f in enumerate(report["findings"], start) if n not in bad]
    start += len(findings)
    report["open_questions"] = [
        q for n, q in enumerate(report["open_questions"], start) if n not in bad
    ]
    return True


_WRITTEN_SQL = (
    "SELECT id::text, level, title, report_md, findings FROM cmap.community "
    "WHERE report_md IS NOT NULL ORDER BY level, id"
)


def split_report(report_md: str) -> tuple[list[str], list[str]]:
    """A report's title and summary lines, and its lines that can be left out."""
    head, _, rest = report_md.partition("\n## ")
    # The first line of ``rest`` is what is left of a section heading.
    lines = [t for t in rest.split("\n")[1:] if t.strip() and not t.startswith("## ")]
    return [t for t in head.split("\n") if t.strip() and not t.startswith("# ")], lines


def without(report_md: str, findings: Any, gone: list[str]) -> tuple[str, list[Any]]:
    """A report with the ``gone`` lines taken out, and the findings they state."""
    lines = report_md.split("\n")
    # Keep a boundary at each cut so adjacent lines cannot recreate a finding.
    remaining = "\n".join("\0" if line in gone else line for line in lines)
    kept = []
    for finding in findings or []:
        text = str(finding.get("text") or "")
        if "\n" in text:
            if text in report_md and text not in remaining:
                continue
        elif text and any(text in line for line in gone):
            continue
        kept.append(finding)
    return "\n".join(line for line in lines if line not in gone), kept


def asked_in(line: str) -> str:
    """The open question a report line shows."""
    return line.removeprefix("- ").strip()


def dismiss_questions(conn: Any, gone: list[str]) -> None:
    """Dismiss the open questions among the ``gone`` lines."""
    conn.execute(
        "UPDATE cmap.open_question SET state = 'dismissed' "
        "WHERE state IN ('open', 'asked') AND question = ANY(%s)",
        ([asked_in(line) for line in gone],),
    )


def _parts(
    conn: Any, community_id: str, title: str | None, report_md: str
) -> tuple[list[str], list[str]]:
    """A stored report as its head (cannot be left out) and its other lines."""
    head, lines = split_report(report_md)
    heads = [str(title or ""), *head]
    heads += [
        r[0]
        for r in conn.execute(
            "SELECT text FROM cmap.translation WHERE kind = 'community' AND ref_id::text = %s "
            "ORDER BY field, lang",
            (community_id,),
        ).fetchall()
    ]
    return [t for t in heads if t.strip() and not t.startswith("# ")], lines


def _count(rows: list[tuple[Any, ...]]) -> dict[str, Any]:
    """What checking the stored reports would ask and cost."""
    counts: dict[str, Any] = {"reports": len(rows), "lines": 0, "questions": 0, "money_lines": 0}
    with get_pool().connection() as conn:
        for community_id, _level, title, report_md, _findings in rows:
            heads, lines = _parts(conn, community_id, title, report_md)
            texts = [*heads, *lines]
            asked = private_talk.questions(_turns(texts), ORIGIN)
            counts["lines"] += len(texts)
            counts["questions"] += len(asked) - len(private_talk.kept_answers(conn, asked))
            counts["money_lines"] += sum(_speaks_of_money(t) for t in texts)
    counts["estimated_usd"] = round(
        # Not the average of what was paid: most of those had only the cheap first
        # look, which these questions do not get.
        counts["questions"] * private_talk.EST_USD
        + counts["money_lines"] * EST_PAY_USD,
        2,
    )
    return counts


def _apply(community_id: str, title: str | None, report_md: str, findings: Any) -> str:
    """Check one stored report and take out what fails; what happened."""
    from brain.intake.mail_copies import _clear_reports  # noqa: PLC0415

    with get_pool().connection() as conn:
        heads, lines = _parts(conn, community_id, title, report_md)
    bad = private_texts([*heads, *lines], stored=True)
    if bad is None:
        return "unchecked"
    if not bad:
        return "kept"
    with get_pool().connection() as conn:
        if any(n < len(heads) for n in bad):
            # Blank and incomplete: the next build writes it again, through this check.
            done = _clear_reports(
                conn,
                " AND id = %s::uuid AND report_md = %s",
                (community_id, report_md),
                reason="failed_check",
            )
            return "blanked" if done else "changed"
        gone = [lines[n - len(heads)] for n in sorted(bad)]
        text, kept = without(report_md, findings, gone)
        done = conn.execute(
            "UPDATE cmap.community SET report_md = %s, findings = %s "
            "WHERE id = %s::uuid AND report_md = %s",
            (text, Json(kept), community_id, report_md),
        ).rowcount
        if done:
            dismiss_questions(conn, gone)
        return "cut" if done else "changed"


def check_stored(write: bool) -> dict[str, Any]:
    """Count the reports that have text; with ``write``, check each and cut what fails."""
    from brain.graph.communities import compose_fallbacks  # noqa: PLC0415

    with get_pool().connection() as conn:
        rows = conn.execute(_WRITTEN_SQL).fetchall()
    counts = _count(rows)
    if not write:
        return counts
    # Topics first: a department or company refilled below is built from them.
    for level in sorted({row[1] for row in rows}):
        at_level = [r for r in rows if r[1] == level]
        with ThreadPoolExecutor(STORED_THREADS) as pool:
            for outcome in pool.map(lambda r: _apply(r[0], r[2], r[3], r[4]), at_level):
                counts[outcome] = counts.get(outcome, 0) + 1
    with get_pool().connection() as conn:
        compose_fallbacks(conn)
    return counts
