"""Take private talk out of email, Teams chats and ClickUp notes before Oracle reads them.

Albert, 2026-12-25 (Q126): what is private about a person is cut out and the
business around it stays. Whole lines are deleted from the rendered conversation;
the stored messages do not change, so a cut can be undone. A conversation with
nothing else left gives no source, and neither does one that as a whole is about
somebody's private matter: one more question, asked three times, decides that for
each email or Teams conversation that had a private line. Every answer is kept by the hash of its
question, so nothing is paid twice and an unchanged conversation keeps its
version. A decision model looks at a conversation's lines first (``first_look``). The rule was tested on real mail: evals/bakeoffs/2026-12-25-private-messages.md.

Job ``check_private_messages`` asks about the stored conversations, newest first.
It fills the kept answers and changes no source. Nothing queues it by itself, nor
the job that then cuts what it found (``cut_private_messages`` in ``ingest``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from psycopg.types.json import Json

from brain import ai_cost
from brain.config import Settings, get_settings
from brain.db import get_pool, insert_job
from brain.intake import first_look
from brain.llm import is_billing_refusal, message_content, parse_json_reply
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.text_util import split_sentences

logger = logging.getLogger(__name__)

KIND = "check_private_messages"
ORIGINS = {
    "email": "a work email thread",
    "teams_chat": "a Teams chat",
    "clickup": "a ClickUp task with its comments",
}
SEAT = "private_talk"
# Only this one passed the test on email and Teams; with any other model the text waits.
TESTED_MODELS = frozenset({"muse-ember-1.1"})
LINES_PER_QUESTION = 40
CONTEXT_LINES = 6
THREADS = 16
MONTHLY_USD = 30.0  # new messages; about twice what they are expected to cost
EST_USD = 0.0004  # one question, when the provider names no price
RUN_SECONDS = 600.0
PAGE = 40  # stored conversations judged at a time
MAX_FAILED_SHARE = 0.1
PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "private_messages.md"
WHOLE_PROMPT_PATH = PROMPT_PATH.with_name("private_whole.md")
# A ClickUp task is about work; it only loses its private lines.
WHOLE_ORIGINS = frozenset({"email", "teams_chat"})
WHOLE_LINES = 40  # shown from the start, of the private lines, and of the others
WHOLE_LINE_CHARS = 240
WHOLE_ASKS = 3  # one answer near the line is partly chance

# A link beside one of these can open the private paper itself.
PAPER_KINDS = frozenset("health pay tax retirement bank job legal".split())
# A bank number may be a supplier's; beside one of these it is taken for a person's.
BANK_KINDS = frozenset("pay tax retirement bank job freelance".split())
_LINK = re.compile(r"https?://", re.IGNORECASE)
# "legal" is also an address for samples, which is about no paper.
_PAPER_ITSELF = PAPER_KINDS - {"legal"}
_PAPER_WORD = re.compile(
    r"pay ?(?:stub|slip|roll|check)|salar|wage|bonus|\btax|\bw-?[24]\b|\b10(?:40|99)\b|\bk-1\b|"
    r"medical|doctor|patient|health|diagnos|insurance|benefit|\bbank|statement|mortgage|loan|"
    r"401 ?\(?k|retirement|pension|resume\b|résumé|\bcv\b|candidate|applicant|hiring|\bhire|"
    r"offer letter|employment|onboarding|terminat|severance|visa\b|immigration|passport|"
    r"licen[sc]e number|\bssn\b|social security|lawsuit|attorney|lawyer|court|"
    r"divorce|custody|settlement|client portal|secure (?:link|file|message|portal)|\be-?sign|"
    r"工资|薪|税|银行|简历|护照|身份证|签证|病",
    re.IGNORECASE,
)
# Where another message begins inside one: a quoted header or a dated note.
_NEXT_MESSAGE = re.compile(
    r"\s*[>|*_ ]*(?:(?:from|sent|发件人)\s*[:：]|on .{6,80} wrote:|"
    r"\d{1,4}[./-]\d{1,2}(?:[./-]\d{2,4})?\s+\S.{0,30}?:)",
    re.IGNORECASE,
)
_QUOTE_SIGNS = re.compile(r"[\s>|*_\"'“”‘’]+")
COPY_CHARS = 22  # shorter than this, a sentence such as "Thank you for your email." says nothing
COPY_SHARE = 0.1  # a sentence marked in fewer of its places is business, marked by mistake
_ALWAYS_COPIED = _PAPER_ITSELF - {"job"} | {"password"}  # however few are marked
_CODE_OR_AMOUNT = re.compile(r"(?=(?:\D*\d){6})[^\w/]*\d[\d.,-]*")  # not a date with slashes
_CENTS = re.compile(r"\d[\d,]*\.\d\d")  # alone on its line this is money, no quantity
# An amount with its currency or rate word. A bare number could be a quantity.
_CHARGE = re.compile(
    r"(?:(?:[$€£¥]|\b(?:usd|rmb|cny|eur|gbp)\b)\s*)+(?P<a>\d[\d,]*(?:\.\d+)?)|"
    r"(?<![\w.,/-])(?P<b>\d[\d,]*(?:\.\d+)?)\s*"
    r"(?:[$€£¥元]|(?:usd|rmb|cny|eur|gbp|dollars?|euros?)\b|"
    r"(?:/|per\b|an?\b)\s*(?:hour|hr|h|day|week|month|design|artwork|image|project)\b)",
    re.IGNORECASE,
)
_SOCIAL_NUMBER = re.compile(
    r"(?<![\d-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])"
)
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{2,4}){3,8}\b")
_BANK_LABEL = re.compile(
    r"\b(?:account|acct|routing|aba|iban)\b[^\d\n]{0,30}(\d[\d -]{5,}\d)?", re.IGNORECASE
)
_LONG_NUMBER = re.compile(r"\d[\d -]{5,}\d")
# A telephone number: no amount, date, or part of a link or a code. Chinese is written
# right against a number, so only Latin letters make it part of a code.
_PHONE = re.compile(
    r"(?<![A-Za-z0-9_$€£¥.,/=-])(?!\d{1,4}[.-]\d{1,2}[.-]\d{2,4}(?!\d))"
    r"\+?\(?\d(?:[ .()-]{0,3}\d){6,14}(?![A-Za-z0-9_/]|[.,]\d)"
)
# Right before a number: it names an order, an article or a parcel, no telephone.
_WORK_NUMBER = re.compile(
    r"(?:\b(?:p\.?o|purchase order|order|invoice|inv|style|sku|upc|item|rfq|awb|tracking)\b|"
    r"订单|单号|款号|发票)[\s.:：#]*(?:(?:no|nr|num|number)\b|号码?)?[\s.:：#]*$",
    re.IGNORECASE,
)
# Chinese text can touch a private number. Only a separated label suggests a signature.
_PHONE_LABEL = re.compile(
    r"(?:\b(?:tel|telephone|phone|ph|cell|mobile|mob|fax|direct|office|main|[tfmocpdw])\b[\s.:：|#(+]*|"
    r"(?:电话|手机|传真)[\s.:：|#(+]+)$",
    re.IGNORECASE,
)
_FILE_NOTE = re.compile(r"\[[^\[\]\n]*attached file[^\[\]\n]*\]")

Turn = dict[str, Any]
Marks = dict[int, str]  # line number -> kind


class PrivateTalkError(RuntimeError):
    """The model could not be asked."""


class UnusableReplyError(PrivateTalkError):
    """The model answered, but not with line numbers."""


class RefusedError(PrivateTalkError):
    """The provider refused over billing; ``state`` is where the next try goes on."""

    def __init__(self, state: dict[str, Any], cause: BaseException) -> None:
        super().__init__(str(cause))
        self.state = state


class Question(NamedTuple):
    sha: str
    prompt: str
    first: int
    last: int
    shown: str = ""  # a conversation's lines, for the first look; empty: none was tested


class Cut(NamedTuple):
    turns: list[Turn]  # empty when nothing but private talk was said
    lines: int  # how many lines were removed


def with_title(turns: list[Turn], title: str | None) -> list[Turn]:
    """The subject or task name goes first, so it is checked with the rest."""
    return [{"speaker": "Subject", "text": title}, *turns] if title else turns


def split_title(turns: list[Turn]) -> tuple[str | None, list[Turn]]:
    """What is left of the title, and the messages."""
    if turns and "timestamp" not in turns[0]:
        return turns[0]["text"], turns[1:]
    return None, turns


def _lines(turns: list[Turn]) -> list[tuple[int, int, str]]:
    """Every sentence with its turn and its line inside that turn."""
    return [
        (t, n, sentence)
        for t, turn in enumerate(turns)
        for n, line in enumerate((turn["text"] or "").split("\n"))
        for sentence in split_sentences(line)
    ]


@lru_cache(maxsize=1)
def _prompt_template(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def questions(
    turns: list[Turn],
    origin: str,
    lines: list[tuple[int, int, str]] | None = None,
) -> list[Question]:
    if lines is None:
        lines = _lines(turns)
    what = ORIGINS.get(origin, "a report about the company's work")  # reports: report_check
    template = _prompt_template(PROMPT_PATH).replace("{{what}}", what)
    out = []
    for first in range(0, len(lines), LINES_PER_QUESTION):
        end = min(first + LINES_PER_QUESTION, len(lines))
        shown = range(max(0, first - CONTEXT_LINES), min(len(lines), end + CONTEXT_LINES))
        data = "\n".join(f"[{i}] {turns[lines[i][0]]['speaker']}: {lines[i][2]}" for i in shown)
        prompt = (
            template.replace("{{first}}", str(first))
            .replace("{{last}}", str(end - 1))
            .replace("{{lines}}", data)
        )
        sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        out.append(Question(sha, prompt, first, end - 1, data if origin in ORIGINS else ""))
    return out


def _is_iban(text: str) -> bool:
    text = text.replace(" ", "")
    if not 15 <= len(text) <= 34:
        return False
    return int("".join(str(int(c, 36)) for c in text[4:] + text[:4])) % 97 == 1


def _number_marks(lines: list[tuple[int, int, str]], marks: Marks) -> Marks:
    """Lines with a person's identity or bank number, for those the model left unmarked."""
    found = {i: "tax" for i, (_, _, text) in enumerate(lines) if _SOCIAL_NUMBER.search(text)}
    if BANK_KINDS.isdisjoint(marks.values()):
        return found
    labelled = False  # a form has the label on one line and the number on the next
    for i, (_, _, text) in enumerate(lines):
        label = _BANK_LABEL.search(text)
        if (
            (label and label[1])
            or (labelled and _LONG_NUMBER.fullmatch(text.strip()))
            or any(_is_iban(m[0]) for m in _IBAN.finditer(text))
        ):
            found[i] = "bank"
        labelled = bool(label and not label[1])
    return found


def all_marks(
    lines: list[tuple[int, int, str]], asked: list[Question], answers: dict[str, Marks]
) -> Marks:
    """What the model marked, and the numbers a fixed rule finds."""
    marks = {line: kind for q in asked for line, kind in answers[q.sha].items()}
    return _number_marks(lines, marks) | marks


def _some(places: list[int], most: int) -> list[int]:
    """At most ``most`` of them, spread evenly."""
    if len(places) <= most:
        return places
    return [places[n * len(places) // most] for n in range(most)]


def whole_question(
    turns: list[Turn], origin: str, marks: Marks, lines: list[tuple[int, int, str]]
) -> Question:
    """Whether the conversation as a whole is about somebody's private matter."""
    shown: dict[str, bool] = {}
    for i, (_, _, text) in enumerate(lines):
        if text.strip():
            shown.setdefault(text.strip(), i in marks)
    said = list(shown.items())
    private = [n for n, (_, marked) in enumerate(said) if marked]
    other = [n for n, (_, marked) in enumerate(said) if not marked]
    places = {
        *range(min(WHOLE_LINES, len(said))),
        *_some(private, WHOLE_LINES),
        *_some(other, WHOLE_LINES),
    }
    data = "\n".join(
        ("[private] " if said[n][1] else "") + said[n][0][:WHOLE_LINE_CHARS]
        for n in sorted(places)
    )
    prompt = (
        WHOLE_PROMPT_PATH.read_text(encoding="utf-8")
        .replace("{{what}}", ORIGINS[origin])
        .replace("{{title}}", split_title(turns)[0] or "-")
        .replace("{{lines}}", data)
    )
    # The number of answers is part of the hash: one kept from a single ask is asked again.
    asked = f"{prompt}\n{WHOLE_ASKS} answers"
    return Question(hashlib.sha256(asked.encode("utf-8")).hexdigest(), prompt, 0, 0)


def _ask_whole(cfg: Settings, question: Question) -> tuple[Marks, float]:
    """What most of the answers say, as line 0, and each answer after it.

    Only a majority of "lines" lets the conversation stay; without any majority it
    is "unsure". One unusable answer raises, and then nothing is kept.
    """
    replies = [_ask(cfg, question, _whole_answer) for _ in range(WHOLE_ASKS)]
    said = [marks[0] for marks, _ in replies]
    most, times = Counter(said).most_common(1)[0]
    result = most if times * 2 > WHOLE_ASKS else "unsure"
    return dict(enumerate([result, *said])), sum(usd for _, usd in replies)


def _whole_answer(reply: str, _question: Question) -> Marks:
    """One answer, as line 0."""
    try:
        answer = parse_json_reply(reply)["answer"]
        if answer in ("whole", "lines", "unsure"):
            return {0: answer}
    except (ValueError, KeyError, TypeError):
        pass
    raise UnusableReplyError("the private-talk check gave no usable reply")


def _marks(reply: str, question: Question) -> Marks:
    marks: Marks = {}
    try:
        for item in parse_json_reply(reply)["private"]:
            first, last = int(item["first"]), int(item["last"])
            if not question.first - CONTEXT_LINES <= first <= last <= question.last + CONTEXT_LINES:
                raise ValueError
            # A marked context line belongs to the question before or after.
            for line in range(max(question.first, first), min(question.last, last) + 1):
                marks[line] = str(item.get("kind") or "other")
        return marks
    except (ValueError, KeyError, TypeError, AttributeError):
        # Not chained: the original error may quote the reply.
        raise UnusableReplyError("the private-talk check gave no usable reply") from None


def _ask(
    cfg: Settings, question: Question, read: Callable[[str, Question], Marks] | None = None
) -> tuple[Marks, float]:
    if not question.shown:
        return _ask_seat(cfg, question, read or _marks)
    nothing: Marks = {}
    return first_look.read(
        cfg,
        first_look.MESSAGE,
        question.shown,
        first_look.about_lines(question.first, question.last),
        question.sha,
        nothing,
        lambda: _ask_seat(cfg, question, read or _marks),
    )


def _ask_seat(
    cfg: Settings, question: Question, read: Callable[[str, Question], Marks]
) -> tuple[Marks, float]:
    usd = 0.0
    for max_tokens in (6000, 12000):
        # No ``parse``: its error would quote the reply.
        body = stage_chat(
            SEAT,
            [{"role": "user", "content": question.prompt}],
            cfg,
            max_tokens=max_tokens,
            reasoning={"effort": "low"},
            response_format={"type": "json_object"},
            timeout=120.0,
            error_cls=PrivateTalkError,
            label="private messages",
            tested_models=TESTED_MODELS,
        )
        cost = ai_cost.reply_cost(body, str(body.get("model") or stage_model(cfg, SEAT) or ""))
        usd += EST_USD if cost is None else cost
        try:
            return read(message_content(body), question), usd
        except UnusableReplyError:
            continue
    raise UnusableReplyError("the private-talk check gave no usable reply twice")


def kept_answers(conn: Any, asked: list[Question]) -> dict[str, Marks]:
    rows = conn.execute(
        "SELECT question_sha256, marks FROM cmap.private_check WHERE question_sha256 = ANY(%s)",
        ([q.sha for q in asked],),
    ).fetchall()
    return {sha: {int(line): kind for line, kind in marks.items()} for sha, marks in rows}


def _keep_many(
    conn: Any,
    rows: list[tuple[str, Marks, float]],
    *,
    stored: bool,
) -> None:
    if not rows:
        return
    unique: dict[str, tuple[Marks, float]] = {}
    for sha, marks, usd in rows:
        unique.setdefault(sha, (marks, usd))
    shas = list(unique)
    marks_json = [
        json.dumps({str(line): kind for line, kind in unique[sha][0].items()}) for sha in shas
    ]
    usds = [unique[sha][1] for sha in shas]
    storeds = [stored] * len(shas)
    conn.execute(
        "INSERT INTO cmap.private_check (question_sha256, marks, usd, stored) "
        "SELECT sha, marks::jsonb, usd, stored "
        "FROM unnest(%s::text[], %s::text[], %s::real[], %s::boolean[]) "
        "AS t(sha, marks, usd, stored) "
        "ON CONFLICT DO NOTHING",
        (shas, marks_json, usds, storeds),
    )


def _keep(conn: Any, sha: str, marks: Marks, usd: float, *, stored: bool) -> None:
    _keep_many(conn, [(sha, marks, usd)], stored=stored)


def _links_to_papers(lines: list[tuple[int, int, str]], marks: Marks) -> set[int]:
    """Links that may open a private paper: the message they stand in speaks of one.

    A link in another message quoted below it stays, and so does one beside a mark that
    is about no paper, such as an address for samples. In doubt the link goes.
    """
    papers = {lines[i][0] for i, kind in marks.items() if kind in PAPER_KINDS}
    parts: list[list[int]] = []
    for i, (t, _, text) in enumerate(lines):
        if not parts or lines[i - 1][0] != t or _NEXT_MESSAGE.match(text):
            parts.append([])
        parts[-1].append(i)
    return {
        i
        for part in parts
        if lines[part[0]][0] in papers
        and any(marks.get(n) in _PAPER_ITSELF or _PAPER_WORD.search(lines[n][2]) for n in part)
        for i in part
        if _LINK.search(lines[i][2])
    }


def _says_something(key: str, text: str) -> bool:
    """Whether a sentence is long and particular enough to be known again as a copy."""
    wide = sum(ord(c) > 0x2E7F for c in key)  # a Chinese sign says about two letters' worth
    words = [w for w in text.split() if w[:1].islower() and "@" not in w]
    return len(key) + wide >= COPY_CHARS and (
        len(words) > 1 or wide > 7 or sum(c.isdigit() for c in key) > 4
    )


def _phones(text: str) -> dict[str, bool]:
    """The telephone numbers in a line and whether a label stands before each.

    Only the last ten digits: "+86" or "1" before a number makes no other number.
    """
    return {
        re.sub(r"\D", "", m[0])[-10:]: bool(_PHONE_LABEL.search(text[: m.start()]))
        for m in _PHONE.finditer(text)
        if not _WORK_NUMBER.search(text[: m.start()])
    }


def _phone_copies(lines: list[tuple[int, int, str]], marks: Marks) -> Marks:
    """Every line with a telephone number that stands in a marked line.

    A number that a business signature shows too stays, and the log counts it. The label
    alone makes no signature: right below a marked line it is the private one again.
    """
    # An account number has as many digits, and an order may have the same ones.
    known = {
        phone: kind
        for i, kind in marks.items()
        if kind != "bank"
        for phone in _phones(lines[i][2])
    }
    if not known:
        return {}
    found: dict[str, list[int]] = {}
    business: set[str] = set()
    for i, (t, _, text) in enumerate(lines):
        if i in marks:
            continue
        for phone, label in _phones(text).items():
            if phone not in known:
                continue
            found.setdefault(phone, []).append(i)
            if label and not any(n in marks and lines[n][0] == t for n in range(i - 3, i)):
                business.add(phone)
    if business:
        logger.warning(
            "private-talk check: %d marked number(s) also stand in a signature and stay there",
            len(business),
        )
    return {i: known[p] for p, places in found.items() if p not in business for i in places}


def _charges(text: str) -> set[Decimal]:
    return {Decimal((m["a"] or m["b"]).replace(",", "")) for m in _CHARGE.finditer(text)}


def _charge_copies(lines: list[tuple[int, int, str]], marks: Marks) -> Marks:
    """Every line with an amount a freelancer charges, whatever words stand around it (Q157)."""
    known = {
        amount for i, kind in marks.items() if kind == "freelance" for amount in _charges(lines[i][2])
    }
    if not known:
        return {}
    return {
        i: "freelance"
        for i, (_, _, text) in enumerate(lines)
        if i not in marks and known & _charges(text)
    }


def _copies(lines: list[tuple[int, int, str]], marks: Marks) -> Marks:
    """The other copies of marked lines and their kinds, as a reply repeats what it answers.

    A copy is the same sentence without quote signs and spaces. A short or general one,
    such as a name or "Thanks", goes only where it stands beside a copy that goes, as
    it does beside the marked line. A login code or an amount in a private bill goes too,
    and a sentence with a number in it that a freelancer charges (Q157).
    """
    keys = [
        "" if _FILE_NOTE.search(text) else _QUOTE_SIGNS.sub("", text).casefold()
        for _, _, text in lines
    ]
    said = [i for i, key in enumerate(keys) if key]
    place = {i: n for n, i in enumerate(said)}
    same: dict[str, list[int]] = {}
    for i in said:
        same.setdefault(keys[i], []).append(i)
    found: Marks = {}
    for i, kind in marks.items():
        if i not in place:
            continue
        if kind in _ALWAYS_COPIED:
            known = bool(_CODE_OR_AMOUNT.fullmatch(keys[i])) or _says_something(
                keys[i], lines[i][2]
            )
        elif kind == "freelance" and re.search(r"\d", keys[i]):
            known = bool(_CENTS.fullmatch(keys[i])) or _says_something(keys[i], lines[i][2])
        else:
            places = same[keys[i]]
            known = _says_something(keys[i], lines[i][2]) and (
                sum(n in marks for n in places) >= COPY_SHARE * len(places)
            )
        if not known:
            continue
        for copy in same[keys[i]]:
            if copy in marks:
                continue
            found[copy] = kind
            for step in (1, -1):
                a, b = place[i] + step, place[copy] + step
                while 0 <= min(a, b) and max(a, b) < len(said):
                    if said[a] not in marks or keys[said[a]] != keys[said[b]]:
                        break
                    if said[b] not in marks:
                        found.setdefault(said[b], marks[said[a]])
                    a, b = a + step, b + step
    return found


def cut(
    turns: list[Turn],
    asked: list[Question],
    answers: dict[str, Marks],
    lines: list[tuple[int, int, str]] | None = None,
    *,
    copies: bool = False,
) -> Cut:
    """``turns`` without their private lines. A turn with none is left as it was.

    ``copies``: a marked line also goes where the conversation repeats it.
    """
    if lines is None:
        lines = _lines(turns)
    marks = all_marks(lines, asked, answers)
    if not marks:
        return Cut(turns, 0)
    if copies:
        marks = marks | _charge_copies(lines, marks)
        marks = marks | _copies(lines, marks)
        marks = marks | _phone_copies(lines, marks)
    gone = set(marks) | _links_to_papers(lines, marks)
    touched = {lines[i][0] for i in gone}
    left: dict[int, dict[int, list[str]]] = {t: {} for t in touched}
    for i, (t, n, text) in enumerate(lines):
        if t in touched and i not in gone:
            left[t].setdefault(n, []).append(text.strip())
    out = []
    for t, turn in enumerate(turns):
        if t in touched:
            text = "\n".join(" ".join(said) for said in left[t].values())
            if not text:
                continue
            turn = {**turn, "text": text}
        out.append(turn)
    if not any(re.search(r"\w", _FILE_NOTE.sub("", turn["text"] or "")) for turn in split_title(out)[1]):
        out = []
    return Cut(out, len(gone))


def applies(conn: Any, origin: str, collected: list[datetime]) -> bool:
    """Whether this conversation is new enough to be checked now."""
    if origin not in ORIGINS or not collected:
        return False
    # Compared in the database: Python cannot hold '-infinity', which reaches them all.
    row = conn.execute(
        "SELECT private_talk_since <= %s FROM cmap.worker_setting WHERE id", (max(collected),)
    ).fetchone()
    return row is None or bool(row[0])


_stopped_at: datetime | None = None  # when this process last found the month's money gone


def money_stop() -> str | None:
    """For /health: conversations with a new question wait until next month."""
    now = datetime.now(UTC)
    if _stopped_at is None or (_stopped_at.year, _stopped_at.month) != (now.year, now.month):
        return None
    return f"this month's ${MONTHLY_USD:.0f} is spent; new conversations wait"


def _read_drop_state(
    conn: Any | None, cfg: Settings, asked: list[Question]
) -> tuple[dict[str, Marks], list[Question]] | None:
    """Read cached answers and stop before any new paid question at the limit."""
    reader: Any
    with get_pool(cfg).connection() if conn is None else nullcontext(conn) as reader:
        answers = kept_answers(reader, asked)
        missing = [q for q in asked if q.sha not in answers]
        if not missing:
            return answers, missing
        spent = reader.execute(
            "SELECT COALESCE(sum(usd), 0) FROM cmap.private_check "
            "WHERE NOT stored AND rule IN ('private', 'report') "
            "AND checked_at >= date_trunc('month', now())"
        ).fetchone()[0]
    global _stopped_at
    if float(spent) >= MONTHLY_USD:
        _stopped_at = datetime.now(UTC)
        logger.error("private-talk check: this month's $%.0f is spent; intake waits", MONTHLY_USD)
        return None
    return answers, missing


def drop_private(conn: Any | None, turns: list[Turn], origin: str) -> Cut | None:
    """The conversation without its private talk; None when this month's money is gone.

    Pass ``conn=None`` to run in three pool-backed phases with zero DB connection
    held while waiting on the model. Passing an explicit ``conn`` reuses the
    caller's transaction without committing or rolling it back.

    A stretch the model gives no usable answer for is removed whole. That answer
    is not kept, so the stretch is asked about again next time.
    """
    cfg = get_settings()
    if not stage_model(cfg, SEAT):
        raise PrivateTalkError(f"no model is set for stage {SEAT}")
    lines = _lines(turns)
    asked = questions(turns, origin, lines=lines)
    state = _read_drop_state(conn, cfg, asked)
    if state is None:
        return None
    answers, missing = state
    if not missing:
        return _leave_out(conn, cfg, turns, origin, asked, answers, lines)

    def one(question: Question) -> tuple[Marks, float] | None:
        try:
            return _ask(cfg, question)
        except UnusableReplyError:
            logger.warning("private-talk check: no usable reply; removed the whole stretch")
            return None

    to_keep: list[tuple[str, Marks, float]] = []
    with ThreadPoolExecutor(min(THREADS, len(missing))) as pool:
        for question, answer in zip(missing, pool.map(one, missing), strict=True):
            if answer is None:
                answers[question.sha] = dict.fromkeys(
                    range(question.first, question.last + 1), "unanswered"
                )
            else:
                answers[question.sha] = answer[0]
                to_keep.append((question.sha, answer[0], answer[1]))
    if to_keep:
        if conn is None:
            with get_pool(cfg).connection() as write_conn:
                _keep_many(write_conn, to_keep, stored=False)
                write_conn.commit()
        else:
            _keep_many(conn, to_keep, stored=False)
    return _leave_out(conn, cfg, turns, origin, asked, answers, lines)


def _leave_out(
    conn: Any | None,
    cfg: Settings,
    turns: list[Turn],
    origin: str,
    asked: list[Question],
    answers: dict[str, Marks],
    lines: list[tuple[int, int, str]],
) -> Cut | None:
    """What is left after the cut; nothing when the whole conversation is private.

    An answer that is unsure or unusable counts as private. The latter is not kept.
    With ``conn=None`` no connection is held while the model answers.
    """
    result = cut(turns, asked, answers, lines=lines, copies=True)
    if not result.lines or not result.turns or origin not in WHOLE_ORIGINS:
        return result
    question = whole_question(turns, origin, all_marks(lines, asked, answers), lines)
    state = _read_drop_state(conn, cfg, [question])
    if state is None:
        return None
    answer = state[0].get(question.sha)
    if answer is None:
        try:
            answer, usd = _ask_whole(cfg, question)
        except UnusableReplyError:
            logger.warning("private-talk check: no usable reply; left the conversation out")
            return Cut([], result.lines)
        if conn is None:
            with get_pool(cfg).connection() as write_conn:
                _keep(write_conn, question.sha, answer, usd, stored=False)
                write_conn.commit()
        else:
            _keep(conn, question.sha, answer, usd, stored=False)
    return result if answer[0] == "lines" else Cut([], result.lines)


def business_of_page(conn: Any | None, texts: list[str]) -> dict[int, str] | None:
    """What stays of a ClickUp page's passages, by passage; None when the money is gone."""
    turns = [{"speaker": "Page", "text": t, "timestamp": "", "n": n} for n, t in enumerate(texts)]
    result = drop_private(conn, turns, "clickup")
    return None if result is None else {turn["n"]: turn["text"] for turn in result.turns}


_STORED_SQL = (
    "SELECT id::text, origin, thread_key, COALESCE(ended_at, started_at, updated_at), title, tier "
    "FROM cmap.intake_thread WHERE verdict = 'kept' AND source_id IS NOT NULL "
    "AND (%(only)s::uuid[] IS NULL OR id = ANY(%(only)s::uuid[])) "
    "AND (%(at)s::timestamptz IS NULL OR "
    "(COALESCE(ended_at, started_at, updated_at), id) < (%(at)s::timestamptz, %(id)s::uuid)) "
    "ORDER BY COALESCE(ended_at, started_at, updated_at) DESC, id DESC LIMIT %(n)s"
)
_COUNTS = (
    "conversations failed cut_conversations left_out whole unsure lines cut_lines words cut_words "
    "reread_passages"
)

# Takes the turns left and the tier; returns the passages to read again and their dollars.
Price = Callable[[list[Turn], str | None], tuple[int, float]]
# Takes a connection, the origin and the thread key; returns the turns Oracle would read.
Render = Callable[[Any, str, str], list[Turn]]
# Takes the settings and a question; returns the answer and its dollars.
Ask = Callable[[Settings, Question], tuple[Marks, float]]


def _words(turns: list[Turn]) -> int:
    return sum(len((turn["text"] or "").split()) for turn in turns)


def check_stored(
    cfg: Settings, state: dict[str, Any], render: Render, price: Price, listed: str = _STORED_SQL
) -> dict[str, Any]:
    """Ask about stored conversations until time, money, the limit or the list runs out.

    ``listed`` is the SQL that gives the next page of them.
    """
    started = time.monotonic()
    counts = dict.fromkeys(_COUNTS.split(), 0) | (state.get("counts") or {})
    kinds = Counter(state.get("kinds") or {})
    report: dict[str, Any] = {
        "after": state.get("after"),
        "max_usd": float(state["max_usd"]),
        "limit": state.get("limit"),
        "threads": state.get("threads"),
        **{k: state[k] for k in ("old_copies", "covered") if k in state},
        "usd": state.get("usd") or 0.0,
        "reread_usd": state.get("reread_usd") or 0.0,
        "cut_threads": list(state.get("cut_threads") or []),
        "whole_threads": list(state.get("whole_threads") or []),
        "unsure_threads": list(state.get("unsure_threads") or []),
        # The answers about the whole conversation were not all the same: read these by hand.
        "split_threads": list(state.get("split_threads") or []),
    }
    refused: list[BaseException] = []

    def finish(why: str) -> dict[str, Any]:
        return {**report, "counts": counts, "kinds": dict(kinds), "stopped": why}

    def one(question: Question, ask: Ask) -> tuple[Marks, float] | None:
        try:
            return ask(cfg, question)
        except Exception as exc:  # one bad question must not stop the rest
            if is_billing_refusal(exc):
                refused.append(exc)
            logger.warning("%s: a question was not answered: %s", KIND, type(exc).__name__)
            return None

    def answer(every: dict[str, Question], ask: Ask) -> dict[str, Marks]:
        """The answers by question; one that got none is absent."""
        with get_pool(cfg).connection() as conn:
            answers = kept_answers(conn, list(every.values()))
        missing = [q for sha, q in every.items() if sha not in answers]
        replies = list(zip(missing, pool.map(lambda q: one(q, ask), missing), strict=True))
        to_keep: list[tuple[str, Marks, float]] = []
        for question, reply in replies:
            if reply is not None:
                answers[question.sha] = reply[0]
                report["usd"] = round(report["usd"] + reply[1], 6)
                to_keep.append((question.sha, reply[0], reply[1]))
        if to_keep:
            with get_pool(cfg).connection() as conn:
                _keep_many(conn, to_keep, stored=True)
                conn.commit()
        if refused:  # this page is asked again; what was answered is kept
            raise RefusedError(finish("refused"), refused[0]) from refused[0]
        return answers

    with ThreadPoolExecutor(THREADS) as pool:
        while True:
            if report["usd"] >= report["max_usd"]:
                return finish("money")
            if time.monotonic() - started >= RUN_SECONDS:
                return finish("time")
            size = PAGE
            if report["limit"] is not None:
                size = min(PAGE, int(report["limit"]) - counts["conversations"] - counts["failed"])
                if size <= 0:
                    return finish("limit")
            at, last = report["after"] or (None, None)
            asking = {"at": at, "id": last, "n": size, "only": report["threads"]}
            with get_pool(cfg).connection() as conn:
                threads = conn.execute(listed, asking).fetchall()
                if not threads:
                    return finish("done")
                read: list[tuple[Any, list[Turn], list[tuple[int, int, str]]]] = []
                asked: dict[Any, list[Question]] = {}
                for t in threads:
                    turns = with_title(render(conn, t[1], t[2]), t[4])
                    lines = _lines(turns)
                    read.append((t, turns, lines))
                    asked[t[0]] = questions(turns, t[1], lines=lines)
            answers = answer({q.sha: q for found in asked.values() for q in found}, _ask)
            complete = [r for r in read if all(q.sha in answers for q in asked[r[0][0]])]
            counts["failed"] += len(read) - len(complete)
            cuts = {
                t[0]: cut(turns, asked[t[0]], answers, lines=ls, copies=True)
                for t, turns, ls in complete
            }
            wholes = {
                t[0]: whole_question(turns, t[1], all_marks(ls, asked[t[0]], answers), ls)
                for t, turns, ls in complete
                if cuts[t[0]].lines and cuts[t[0]].turns and t[1] in WHOLE_ORIGINS
            }
            said = answer({q.sha: q for q in wholes.values()}, _ask_whole)
            for thread, turns, lines in complete:
                found, result = asked[thread[0]], cuts[thread[0]]
                if thread[0] in wholes:
                    replies = said.get(wholes[thread[0]].sha, {0: "unsure"})
                    about = replies[0]
                    if len(set(replies.values())) > 1:
                        report["split_threads"].append(thread[0])
                    if about != "lines":
                        counts[about] += 1
                        report[f"{about}_threads"].append(thread[0])
                        result = Cut([], result.lines)
                counts["conversations"] += 1
                counts["lines"] += len(lines)
                counts["words"] += _words(turns)
                if result.lines:
                    counts["cut_conversations"] += 1
                    counts["left_out"] += not result.turns
                    counts["cut_lines"] += result.lines
                    counts["cut_words"] += _words(turns) - _words(result.turns)
                    report["cut_threads"].append(thread[0])
                    if result.turns:
                        passages, usd = price(result.turns, thread[5])
                        counts["reread_passages"] += passages
                        report["reread_usd"] = round(report["reread_usd"] + usd, 4)
                    kinds.update(kind for q in found for kind in answers[q.sha].values())
            report["after"] = [threads[-1][3].isoformat(), threads[-1][0]]
            if counts["failed"] > MAX_FAILED_SHARE * (counts["conversations"] + counts["failed"]):
                return finish("failures")


def handle_check_private_messages(job: dict[str, Any]) -> None:
    """One run. Start it with ``{"max_usd": 5, "limit": 1000}``; no limit reads them all.

    ``threads`` holds intake thread ids, for a run over just those. ``old_copies``,
    true or a list of source ids, takes the open sources no conversation leads to
    instead; with ``"limit": 0`` it only lists which of them need no question.
    """
    from brain.intake import old_copies  # noqa: PLC0415  (it imports this module)
    from brain.intake.ingest import reread_price, stored_turns  # noqa: PLC0415  (the same)

    cfg = get_settings()
    payload = job.get("payload") or {}
    if not stage_model(cfg, SEAT):
        raise PrivateTalkError(f"no model is set for stage {SEAT}")
    if not payload.get("max_usd"):
        raise ValueError("max_usd is required")
    now = datetime.now(UTC)
    old = bool(payload.get("old_copies"))
    if old and "covered" not in payload:
        with get_pool(cfg).connection() as conn:
            payload = payload | old_copies.sort_out(conn, payload["old_copies"])
    try:
        report = check_stored(
            cfg,
            payload,
            old_copies.render if old else lambda conn, o, key: stored_turns(conn, o, key, now),
            lambda turns, tier: reread_price(cfg, turns, tier),
            old_copies.LISTED_SQL if old else _STORED_SQL,
        )
    except RefusedError as exc:
        with get_pool(cfg).connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = payload || %s::jsonb WHERE id = %s",
                (Json(exc.state), job["id"]),
            )
            conn.commit()
        raise
    with get_pool(cfg).connection() as conn:
        if report["stopped"] == "time":
            insert_job(conn, KIND, {k: v for k, v in report.items() if k != "stopped"})
        conn.execute(
            "UPDATE cmap.job SET payload = payload || %s::jsonb WHERE id = %s",
            (Json({"report": report}), job["id"]),
        )
        conn.commit()
    logger.info("%s: %s", KIND, {k: v for k, v in report.items() if not k.endswith("_threads")})
