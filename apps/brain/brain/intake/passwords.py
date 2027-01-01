"""Take passwords and login codes out of chats, email and ClickUp before they are stored.

``screen`` blanks a message whose text labels its credential ("password: x").
People also send the value alone, on the next line or in the next message. Here
a cheap word check picks the lines worth asking about, a model points at the
values, and code deletes each value from every field. The rest is kept. A
question that gets no answer raises, so the messages are read again later
instead of being stored unchecked. Nothing here logs or raises message text.
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import re
from collections import OrderedDict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any, NamedTuple

from brain.config import Settings, get_settings
from brain.db import get_pool
from brain.intake.clean import html_to_text
from brain.intake.private_papers import PRIVATE_NUMBER
from brain.llm import message_content, parse_json_reply
from brain.seats import stage_model
from brain.stage_chat import stage_chat

logger = logging.getLogger(__name__)

PASSWORD_REMOVED = "[password removed]"
CONTEXT_LINES = 6
LINES_PER_QUESTION = 60
PASSWORD_THREADS = 8
ASK_CACHE_MAXSIZE = 512
MIN_CHARS, MAX_CHARS = 4, 200
COMMON_CHARS = 6  # a shorter value may be ordinary text elsewhere
PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "passwords.md"

CREDENTIAL_WORD = re.compile(
    r"pass\s?word|\bpass[ :=]+(?=\S*\d)|pass\s?code|passwd|\bpwd?\b"
    r"|\blog[ -]?in\b|\bsign[ -]?in\b|\bauthentication\b|credential|user\s?name"
    r"|(?<![A-Za-z])(api|access|secret|security|license|product|activation|private|system)[ _-]?keys?\b"
    r"|(?<![A-Za-z])(token|secret)s?\b|verification|\b(2fa|mfa|otp|pin)\b|one[- ]time"
    r"|密码|口令|验证码|账号|contrase[nñ]a|\bclave\b",
    re.IGNORECASE,
)
_CODE_WORD = re.compile(r"\bcodes?\b", re.IGNORECASE)
_NUMERIC_CODE = r"(?:\d{4,8}|\d{3}-\d{3})"
_CODE_ALONE = re.compile(rf"\W*{_NUMERIC_CODE}\W*")
_SHORT_WITH_CODE = re.compile(rf"(?=.{{4,40}}$).*(?<!\S){_NUMERIC_CODE}(?!\S)")  # "448210 thanks"
# Letters, digits and a symbol run together: a password with no word near it.
# The name of a picture inside an email ("[cid:image001.png@01AB...]") is none.
_SHAPE = re.compile(
    r"(?<!\S)(?![$#+(])(?!\S*(cid:|://|www\.|\.com|\.net))(?=\S*[A-Za-z])(?=\S*\d)"
    r"(?=\S*[!@$%^&*])\S{8,40}(?!\S)"
)
_HAS_DIGIT = re.compile(r"\S*\d\S*")
# An item number (AB12CDEF01), a DesignFlow price or RFQ code (letters and digits
# mixed, a dash, digits: ABCD1-23456, AB1C2DE-3456-ABCD-A) or a licensor's
# submission number (ABCDEF-12345AB-20260102-123456, ABCDEF20-ABCDEF-123456).
_ITEM_CODE = re.compile(
    r"[A-Z]{2}[A-Z0-9]{6,8}\d{2}[A-Z]?(-[A-Z]{2})?"
    r"|[A-Z]{3,10}-\d{5}[A-Z]{2}-\d{8}-\d{6}"
    r"|[A-Z0-9]{2,8}-[A-Z]{3,12}-\d{5,6}"
)
_RFQ_CODE = re.compile(r"(?=[A-Z]*\d)(?=\d*[A-Z])[A-Z0-9]{4,10}-\d{3,14}(-[A-Z]{2,6}(-[A-Z])?)?")
_RFQ_CONTEXT = re.compile(r"\b(?:designflow|rfqs?|quotes?|prices?|pricing|costs?|skus?|items?|styles?)\b", re.I)
# Order numbers and barcodes; a login code can look the same.
_ORDER_NUMBER = re.compile(r"\d{7}|\d{12}|\d[A-Z]{2}[A-Z0-9]{3}")
# A date, or a parcel, waybill or container number.
_DATE_OR_TRACKING = re.compile(
    r"\d{1,4}([-/.])\d{1,2}\1\d{1,4}|\d{1,2}-(?i:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*-\d{2,4}"
    r"|1Z[A-Z0-9]{16}|[A-Z]{3}U\d{7}|\d{10}|\d{12}|\d{15}|\d{20}|\d{22}"
)
# On the value's own line. "First pass: ok" must not make a whole chat one about signing in.
_LABEL = re.compile(r"\b(?:pass|wi-?fi)\s*[:=：]\s*(?=\S)", re.IGNORECASE)
_SYMBOL_SHAPE = re.compile(r"(?=\S*[A-Za-z])(?=\S*\d)(?=\S*[!@$%^&*])\S+")
# "Garden2041x": item, order and submission numbers have no small letters, a date has dashes.
_MIXED_SHAPE = re.compile(r"(?=\S*[a-z])(?=\S*[A-Z])(?=\S*\d)[A-Za-z0-9]{8,}")
# One word with a digit, a dash or a symbol, and no address, link or price.
_LONE = re.compile(r"(?!\S*(://|www\.|\.com|\.net|cid:))(?![$#+(])(?=\S*[A-Za-z])(?=\S*[\d!@$%^&*_-])\S{6,40}")
SHORT_CODE = 8
_ADDRESS_LAST = re.compile(r"\S@\S+$")
_LABELLED = re.compile(
    r"(?:pass\s?word|pass\s?code|passwd|\bpwd?\b|\b(?:pass|wi-?fi)(?=\s*[:=：])|密码|口令|contrase[nñ]a)\s*"
    r"(?:[:=：]|\bis\b(?!\s+(?:incorrect|wrong|invalid|expired|missing|not working)[.!?]*\s*$))"
    r"\s*(\S.*)",
    re.IGNORECASE,
)
# Provider ids, dates and links: a code such as "2026" must not break them.
_NOT_TEXT = re.compile(r"(^|_)(id|at|hash|etag)$|Id$|DateTime$|^(changeKey|webUrl|webLink)$")
_KEY_START = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_KEY_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")


class Removed(NamedTuple):
    values: int
    guessed: bool  # some were only suspects: the model gave no usable answer
    secrets: tuple[str, ...] = ()
    plain_words: tuple[tuple[str, str], ...] = ()  # a secret word, with the line it stood on


class PasswordCheckError(RuntimeError):
    """The model could not be asked."""


def _text(record: dict[str, Any]) -> str:
    """A provider message, a stored row or a passage as plain lines."""
    if "passage" in record:
        return str(record["passage"])
    raw = record["raw"] or {} if "raw" in record else record
    parts = [record.get("body_text"), raw.get("subject")]
    parts += [(raw.get(k) or {}).get("content") for k in ("uniqueBody", "body")]
    return "\n".join(html_to_text(str(part)) for part in parts if part)


def _worth_asking(lines: list[str], lone: Iterable[str] = ()) -> list[int]:
    """The lines to show the model: each suspect with its neighbours.

    ``lone`` are values that are a whole message: suspects without any word near them.
    """
    lone = set(lone)
    lines = [line.replace(PASSWORD_REMOVED, "") for line in lines]  # our mark is no suspect
    code_near: set[int] = set()
    for i, line in enumerate(lines):
        if _CODE_WORD.search(line):
            code_near.update(range(i - CONTEXT_LINES, i + CONTEXT_LINES + 1))
    shown: set[int] = set()
    for i, line in enumerate(lines):
        if (
            CREDENTIAL_WORD.search(line)
            or _LABEL.search(line)
            or line.strip() in lone
            or _SHAPE.search(line)
            or (i in code_near and (_CODE_ALONE.fullmatch(line) or _SHORT_WITH_CODE.match(line)))
        ):
            shown.update(range(max(0, i - CONTEXT_LINES), min(len(lines), i + CONTEXT_LINES + 1)))
    return sorted(shown)


def _is_email(record: dict[str, Any]) -> bool:
    raw = record["raw"] or {} if "raw" in record else record
    return "uniqueBody" in raw or "toRecipients" in raw


def _own_text(record: dict[str, Any]) -> str:
    """What the sender wrote, without the history under it."""
    if written := record.get("passage") or record.get("body_text"):
        return str(written)
    raw = record["raw"] or {} if "raw" in record else record
    return html_to_text(str((raw.get("uniqueBody") or raw.get("body") or {}).get("content") or ""))


def _is_known_number(value: str, line: str, before: str) -> bool:
    """Only item, RFQ, price, order or tracking numbers, or dates."""
    # A password can look like an RFQ code: the label beside or before it must say so.
    context = line.replace(value, "").strip(" \t.,;:()") or before
    words = [word.strip(".,;:()") for word in value.split()]
    return all(
        _ITEM_CODE.fullmatch(word)
        or _ORDER_NUMBER.fullmatch(word)
        or _DATE_OR_TRACKING.fullmatch(word)
        or (_RFQ_CODE.fullmatch(word) and _RFQ_CONTEXT.search(context))
        for word in words
    )


def _goes(value: str, line: str, before: str, near: str, *, alone: bool) -> bool:
    """Whether a value the model points at is taken out.

    The model takes item and order numbers for passwords, so something else has to
    speak for one too: a sign-in word in ``near``, a label on the line, an email
    address right before it, a chat message that holds nothing else, the look of a
    password (a symbol, or small and capital letters, with a digit), or the word "code"
    with a short value. One of them is enough.
    """
    lead = line[: line.find(value)].strip()
    return bool(
        alone
        or CREDENTIAL_WORD.search(near)
        or _LABEL.search(line)
        or _ADDRESS_LAST.search(lead or before)
        or any(
            _SYMBOL_SHAPE.fullmatch(word) or _MIXED_SHAPE.fullmatch(word.strip(".,;:()"))
            for word in value.split()
        )
        or (
            _CODE_WORD.search(near)
            and len(value) <= SHORT_CODE
            and ("-" not in value or re.fullmatch(_NUMERIC_CODE, value))
        )
    )


def beside_secret_word(value: str, text: str, at: int) -> bool:
    """Whether the ``value`` at ``at`` in ``text`` has a word for a secret beside it:
    a password, a login, or an identity, social security, tax or bank number.

    On its own line or the three before it. "code" counts for a short value that is
    no order number. An email address right before it counts too: a login is often
    sent as the two together.
    """
    end = text.find("\n", at)
    lines = [line for line in text[:at].split("\n")[:-1] if line.strip()][-3:]
    line = text[text.rfind("\n", 0, at) + 1 : end if end >= 0 else len(text)]
    near = re.sub(r"\S+://\S+", "", "\n".join([*lines, line]).replace(PASSWORD_REMOVED, ""))
    return bool(
        CREDENTIAL_WORD.search(near)
        or PRIVATE_NUMBER.search(near)
        or _LABEL.search(near)
        or (_ADDRESS_LAST.search(text[:at].rstrip()) and not _is_known_number(value, line, ""))
        or (
            _CODE_WORD.search(near)
            and len(value) <= SHORT_CODE
            and not _is_known_number(value, line, "")
        )
    )


def _suspects(lines: tuple[str, ...]) -> list[tuple[int, str]]:
    """What the word check itself points at, for when the model has no answer.

    What stands after a password label, values with a digit on a password line or
    the two after it, codes sent alone and password shapes. Order and item numbers
    elsewhere stay.
    """
    out: list[tuple[int, str]] = []
    for n, line in enumerate(lines):
        if match := _LABELLED.search(line):
            value = match[1].rstrip()
            # A long paragraph would be discarded below. Keep its leading token.
            if len(value) > MAX_CHARS:
                value = value.split(maxsplit=1)[0]
            out.append((n, value))
        if any(CREDENTIAL_WORD.search(near) for near in lines[max(0, n - 2) : n + 1]):
            out += [(n, word) for word in _HAS_DIGIT.findall(line)]
        elif _CODE_ALONE.fullmatch(line):
            out.append((n, line.strip()))
        else:
            out += [(n, match.group()) for match in _SHAPE.finditer(line)]
    return out


def _placed(lines: tuple[str, ...], n: int, value: str) -> tuple[int, str]:
    """The mark on a line that holds its value; an invented value is no answer."""
    if len(value) >= MIN_CHARS and not (0 <= n < len(lines) and value in lines[n]):
        n = next((i for i, line in enumerate(lines) if value in line), -1)
        if n < 0:
            raise ValueError("a mark names a value that is not in the lines")
    return n, value


@lru_cache(maxsize=1)
def _prompt_template(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _prompt(lines: tuple[str, ...]) -> str:
    data = "\n".join(f"[{n}] {line}" for n, line in enumerate(lines))
    return _prompt_template(PROMPT_PATH).replace("{{lines}}", data)


def _sha(prompt: str) -> str:
    # Earlier saved marks omitted tokens longer than MAX_CHARS.
    return hashlib.sha256(b"password-v2:" + prompt.encode("utf-8")).hexdigest()


def _to_offsets(
    lines: tuple[str, ...], found: tuple[tuple[int, str], ...]
) -> tuple[tuple[int, int, int], ...]:
    return tuple((n, lines[n].index(value), len(value)) for n, value in found)


def _from_offsets(
    lines: tuple[str, ...], offsets: Iterable[tuple[int, int, int] | list[int]]
) -> tuple[tuple[int, str], ...]:
    return tuple((int(item[0]), lines[int(item[0])][int(item[1]) : int(item[1]) + int(item[2])]) for item in offsets)


class _ShaCache:
    """Bounded SHA-256 -> offset-tuple cache so raw lines are never kept in RAM."""

    def __init__(self, maxsize: int = ASK_CACHE_MAXSIZE) -> None:
        self._maxsize = maxsize
        self._data: OrderedDict[str, tuple[tuple[tuple[int, int, int], ...], bool]] = OrderedDict()
        self._lock = Lock()

    def get(self, sha: str) -> tuple[tuple[tuple[int, int, int], ...], bool] | None:
        with self._lock:
            hit = self._data.get(sha)
            if hit is not None:
                self._data.move_to_end(sha)
            return hit

    def put(self, sha: str, offsets: tuple[tuple[int, int, int], ...], guessed: bool) -> None:
        with self._lock:
            self._data[sha] = (offsets, guessed)
            self._data.move_to_end(sha)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)

    def cache_clear(self) -> None:
        with self._lock:
            self._data.clear()

    def cache_info(self) -> tuple[int, int]:
        with self._lock:
            return len(self._data), self._maxsize


_ask_cache = _ShaCache(ASK_CACHE_MAXSIZE)


def _kept_many(conn: Any, shas: list[str]) -> dict[str, list[list[int]]]:
    if not shas:
        return {}
    rows = conn.execute(
        "SELECT question_sha256, marks FROM cmap.private_check WHERE question_sha256 = ANY(%s)",
        (shas,),
    ).fetchall()
    return {str(sha): marks for sha, marks in rows}


def _save_many(conn: Any, rows: list[tuple[str, tuple[tuple[int, int, int], ...]]]) -> None:
    if not rows:
        return
    unique: dict[str, tuple[tuple[int, int, int], ...]] = {}
    for sha, offsets in rows:
        unique.setdefault(sha, offsets)
    shas = list(unique)
    marks_json = [json.dumps([[n, at, size] for n, at, size in unique[sha]]) for sha in shas]
    conn.execute(
        "INSERT INTO cmap.private_check (question_sha256, rule, marks) "
        "SELECT sha, 'password', marks::jsonb "
        "FROM unnest(%s::text[], %s::text[]) AS t(sha, marks) "
        "ON CONFLICT DO NOTHING",
        (shas, marks_json),
    )


def _password_stage(settings: Settings) -> str | None:
    if stage_model(settings, "ops_credential_screen"):
        return "ops_credential_screen"
    if stage_model(settings, "flat"):
        return "flat"
    return None


class _AskCallable:
    def __call__(
        self,
        lines: tuple[str, ...],
        *,
        use_ram_cache: bool = True,
        prompt: str | None = None,
        sha: str | None = None,
        cfg: Settings | None = None,
    ) -> tuple[tuple[tuple[int, str], ...], bool]:
        """The line and exact text of each secret in ``lines``, and whether it was a guess."""
        if prompt is None:
            prompt = _prompt(lines)
        if sha is None:
            sha = _sha(prompt)
        if use_ram_cache:
            hit = _ask_cache.get(sha)
            if hit is not None:
                return _from_offsets(lines, hit[0]), hit[1]
        settings = cfg if cfg is not None else get_settings()
        stage = _password_stage(settings) or "flat"
        marks: list[tuple[int, str]] | None = None
        for max_tokens in (6000, 12000):
            # No ``parse``: its error would quote the reply, and so the password.
            body = stage_chat(
                stage,
                [{"role": "user", "content": prompt}],
                settings,
                max_tokens=max_tokens,
                reasoning={"effort": "low"},
                response_format={"type": "json_object"},
                timeout=60.0,
                error_cls=PasswordCheckError,
                label="password check",
            )
            try:
                marks = [
                    _placed(lines, int(mark["line"]), str(mark["value"]).strip())
                    for mark in parse_json_reply(message_content(body))["secrets"]
                ]
                break
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        guessed = marks is None
        if marks is None:
            # One message the model cannot answer for must not stop the mailbox.
            logger.warning("password check: no usable reply; removed every suspect value")
            marks = _suspects(lines)
        else:
            logger.info("password check: answered, %d value(s) found", len(marks))
        found = tuple(
            (n, value)
            for n, value in marks
            if 0 <= n < len(lines)
            and len(value) >= MIN_CHARS
            # A long text is no value, but a long token in one piece is.
            and (len(value) <= MAX_CHARS or not re.search(r"\s", value))
            and value in lines[n]
        )
        if use_ram_cache and not guessed:
            _ask_cache.put(sha, _to_offsets(lines, found), False)
        return found, guessed

    def cache_clear(self) -> None:
        _ask_cache.cache_clear()

    def cache_info(self) -> tuple[int, int]:
        return _ask_cache.cache_info()


_ask = _AskCallable()


def _without(value: Any, secrets: list[str]) -> Any:
    """``value`` with each secret removed from every string in it."""
    if isinstance(value, str):
        for secret in secrets:
            for form in dict.fromkeys((secret, html.escape(secret), html.escape(secret, False))):
                value = re.sub(rf"(?<!\w){re.escape(form)}(?!\w)", PASSWORD_REMOVED, value)
        return value
    if isinstance(value, dict):
        return {
            k: v if isinstance(v, str) and _NOT_TEXT.search(k) else _without(v, secrets)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_without(v, secrets) for v in value]
    return value


def older_copy(removed: Removed) -> Callable[[Any], Any]:
    """What takes the same secrets out of an older copy of the conversation."""
    secrets = sorted(removed.secrets, key=len, reverse=True)

    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [clean(v) for v in value]
        if not isinstance(value, str):
            return value
        value = _without(value, secrets)
        for word, line in removed.plain_words:
            # Only on its own line: the word may be ordinary elsewhere.
            whole = re.compile(rf"(^|: ){re.escape(line.strip())}[ \t]*$", re.MULTILINE)
            for match in reversed(list(whole.finditer(value))):
                value = value[: match.start()] + _without(match.group(), [word]) + value[match.end() :]
        return value

    return clean


def _resolve_password_blocks(
    blocks: list[tuple[list[int], tuple[str, ...], str, str]],
    conn: Any,
    *,
    use_pool: bool,
    cfg: Settings,
) -> dict[str, tuple[tuple[tuple[int, str], ...], bool]]:
    use_db = conn is not None or use_pool
    if use_db:
        shas = list(dict.fromkeys(sha for _, _, _, sha in blocks))
        if use_pool and conn is None:
            with get_pool(cfg).connection() as read_conn:
                cached_marks = _kept_many(read_conn, shas)
        else:
            cached_marks = _kept_many(conn, shas)
    else:
        cached_marks = {}
    answers: dict[str, tuple[tuple[tuple[int, str], ...], bool]] = {}
    missing_by_sha: dict[str, tuple[tuple[str, ...], str]] = {}
    for _block, text, prompt, sha in blocks:
        if sha in cached_marks:
            answers[sha] = (_from_offsets(text, cached_marks[sha]), False)
        elif sha not in missing_by_sha:
            missing_by_sha[sha] = (text, prompt)
    to_save: list[tuple[str, tuple[tuple[int, int, int], ...]]] = []
    if missing_by_sha:
        missing_items = list(missing_by_sha.items())

        def one(
            item: tuple[str, tuple[tuple[str, ...], str]],
        ) -> tuple[tuple[tuple[int, str], ...], bool]:
            sha_key, (text_block, prompt_text) = item
            return _ask(
                text_block,
                use_ram_cache=not use_db,
                prompt=prompt_text,
                sha=sha_key,
                cfg=cfg,
            )

        if len(missing_items) == 1:
            fetched = [one(missing_items[0])]
        else:
            with ThreadPoolExecutor(min(PASSWORD_THREADS, len(missing_items))) as pool:
                fetched = list(pool.map(one, missing_items))
        for (sha_key, (text_block, _)), (found, guessed) in zip(
            missing_items, fetched, strict=True
        ):
            answers[sha_key] = (found, guessed)
            if use_db and not guessed:
                to_save.append((sha_key, _to_offsets(text_block, found)))
    if to_save:
        if use_pool and conn is None:
            with get_pool(cfg).connection() as write_conn:
                _save_many(write_conn, to_save)
                write_conn.commit()
        else:
            _save_many(conn, to_save)
    return answers


def strip_passwords(
    records: Iterable[dict[str, Any]],
    conn: Any = None,
    *,
    use_pool: bool = False,
) -> Removed:
    """Delete secrets from one conversation's messages, in place.

    ``records`` are provider messages, or stored rows with ``body_text`` and ``raw``.
    With ``use_pool=True`` (and ``conn=None``), checks and stores answers in
    ``cmap.private_check`` using short pool checkouts with zero DB connection held
    during model calls. With ``conn`` provided, reuses the caller's transaction
    without committing. With neither, uses the bounded SHA-256 offset RAM cache.
    """
    records = list(records)
    lines: list[str] = []
    owner: list[int] = []
    texts: list[str] = []
    for n, record in enumerate(records):
        texts.append(_text(record).replace(PASSWORD_REMOVED, ""))
        own = _text(record).split("\n")
        lines += own
        owner += [n] * len(own)
    sent = [_own_text(record).strip() for record in records if "passage" not in record]
    ask = _worth_asking(
        lines, [text for text in sent if _LONE.fullmatch(text) and not _is_known_number(text, text, "")]
    )
    if not ask:
        return Removed(0, False)
    cfg = get_settings()
    if not _password_stage(cfg):
        raise PasswordCheckError("the password check has no model")
    blocks: list[tuple[list[int], tuple[str, ...], str, str]] = []
    for start in range(0, len(ask), LINES_PER_QUESTION):
        block = ask[start : start + LINES_PER_QUESTION]
        text = tuple(lines[i] for i in block)
        prompt = _prompt(text)
        blocks.append((block, text, prompt, _sha(prompt)))
    answers = _resolve_password_blocks(blocks, conn, use_pool=use_pool, cfg=cfg)
    guess = False
    conversation = "\n".join(texts)
    everywhere: set[str] = set()
    only_in: dict[int, set[str]] = {}
    plain_words: list[tuple[str, str]] = []
    for block, text, _prompt_text, sha in blocks:
        found, guessed = answers[sha]
        guess |= guessed and bool(found)
        for n, secret in found:
            at = block[n]
            mine = owner[at]
            email = _is_email(records[mine])
            # An email brings its history along; a chat message is short, so all of the chat counts.
            near = "\n".join(texts[max(0, mine - 1) : mine + 1]) if email else conversation
            earlier = (i for i in range(at - 1, -1, -1) if lines[i].strip())
            last = next(earlier, None)
            before = lines[last].strip() if last is not None and (not email or owner[last] == mine) else ""
            alone = not (
                email or "passage" in records[mine] or re.search(r"\w", texts[mine].replace(secret, ""))
            )
            # Somebody asked for a login earlier, or the email says nothing else: only a
            # number of a known kind stays. So too for a message fresh from its provider:
            # the rest of its conversation is not here, and stored text is read before
            # the two are checked together.
            asked = (
                not {"raw", "passage"} & records[mine].keys()
                or CREDENTIAL_WORD.search(conversation)
                or not re.search(r"\w", _own_text(records[mine]).replace(secret, ""))
            )
            if not _goes(secret, lines[at], before, near, alone=alone) and (
                not asked or _is_known_number(secret, lines[at], before)
            ):
                continue
            # A plain word, a number or a short value may be ordinary elsewhere in the chat.
            if secret.isalpha() or secret.isdigit() or len(secret) < COMMON_CHARS:
                only_in.setdefault(owner[block[n]], set()).add(secret)
                plain_words.append((secret, text[n]))
            else:
                everywhere.add(secret)
    for n, record in enumerate(records):
        secrets = sorted(everywhere | only_in.get(n, set()), key=len, reverse=True)
        if not secrets:
            continue
        record.update(_without(record, secrets))
        left = "" if "passage" in record else _text(record)
        if any(re.search(rf"(?<!\w){re.escape(s)}(?!\w)", left) for s in secrets):
            # Formatting splits the value inside the HTML: keep the plain text only.
            raw = record["raw"] if "raw" in record else record
            for key in ("uniqueBody", "body"):
                if raw.get(key):
                    text = _without(html_to_text(str(raw[key].get("content") or "")), secrets)
                    raw[key] = {"contentType": "text", "content": text}
    count = len(everywhere) + sum(map(len, only_in.values()))
    return Removed(count, guess, tuple(sorted(everywhere)), tuple(plain_words))


def _without_private_keys(texts: list[str]) -> list[str]:
    """Cut each private key as a whole, also one that runs on into the next passages."""
    out: list[str] = []
    inside = False
    for text in texts:
        if inside:
            end = _KEY_END.search(text)
            text = PASSWORD_REMOVED + (text[end.end() :] if end else "")
            inside = end is None
        while start := _KEY_START.search(text):
            end = _KEY_END.search(text, start.end())
            text = text[: start.start()] + PASSWORD_REMOVED + (text[end.end() :] if end else "")
            inside = end is None
        # The end of a key that an overlapping passage begins with.
        while end := _KEY_END.search(text):
            text = PASSWORD_REMOVED + text[end.end() :]
        out.append(text)
    return out


def clean_passages(texts: list[str]) -> list[str]:
    """One source's passages without their secrets."""
    records = [{"passage": text} for text in _without_private_keys(texts)]
    strip_passwords(records)
    return [record["passage"] for record in records]
