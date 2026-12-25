"""Take passwords and login codes out of chats and email before they are stored.

``screen`` blanks a message whose text labels its credential ("password: x").
People also send the value alone, on the next line or in the next message. Here
a cheap word check picks the lines worth asking about, a model points at the
values, and code deletes each value from every field. The rest is kept. A
question that gets no answer raises, so the messages are read again later
instead of being stored unchecked. Nothing here logs or raises message text.
"""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from brain.config import get_settings
from brain.intake.clean import html_to_text
from brain.llm import message_content, parse_json_reply
from brain.seats import stage_model
from brain.stage_chat import stage_chat

logger = logging.getLogger(__name__)

PASSWORD_REMOVED = "[password removed]"
CONTEXT_LINES = 6
LINES_PER_QUESTION = 60
MIN_CHARS, MAX_CHARS = 4, 200
PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "passwords.md"

_WORD = re.compile(
    r"pass\s?word|\bpass[ :=]+(?=\S*\d)|pass\s?code|passwd|\bpwd?\b"
    r"|\blog[ -]?in\b|\bsign[ -]?in\b|credential|user\s?name|\b(api|access|secret|security|license|product|activation) ?key\b"
    r"|\btoken\b|verification|\b(2fa|mfa|otp|pin)\b|one[- ]time"
    r"|密码|口令|验证码|账号|contrase[nñ]a|\bclave\b",
    re.IGNORECASE,
)
_CODE_WORD = re.compile(r"\bcodes?\b", re.IGNORECASE)
_CODE_ALONE = re.compile(r"\W*\d{4,8}\W*")
_SHORT_WITH_CODE = re.compile(r"(?=.{4,40}$).*(?<!\S)\d{4,8}(?!\S)")  # "448210 thanks"
# Letters, digits and a symbol run together: a password with no word near it.
_SHAPE = re.compile(
    r"(?<!\S)(?![$#+(])(?!\S*(://|www\.|\.com|\.net))(?=\S*[A-Za-z])(?=\S*\d)"
    r"(?=\S*[!@$%^&*])\S{8,40}(?!\S)"
)
_HAS_DIGIT = re.compile(r"\S*\d\S*")


class Removed(NamedTuple):
    values: int
    guessed: bool  # some were only suspects: the model gave no usable answer


class PasswordCheckError(RuntimeError):
    """The model could not be asked."""


def _text(record: dict[str, Any]) -> str:
    """A provider message or a stored row as plain lines."""
    raw = record["raw"] or {} if "raw" in record else record
    parts = [record.get("body_text"), raw.get("subject")]
    parts += [(raw.get(k) or {}).get("content") for k in ("uniqueBody", "body")]
    return "\n".join(html_to_text(str(part)) for part in parts if part)


def _worth_asking(lines: list[str]) -> list[int]:
    """The lines to show the model: each suspect with its neighbours."""
    code_near: set[int] = set()
    for i, line in enumerate(lines):
        if _CODE_WORD.search(line):
            code_near.update(range(i - CONTEXT_LINES, i + CONTEXT_LINES + 1))
    shown: set[int] = set()
    for i, line in enumerate(lines):
        if (
            _WORD.search(line)
            or _SHAPE.search(line)
            or (i in code_near and (_CODE_ALONE.fullmatch(line) or _SHORT_WITH_CODE.match(line)))
        ):
            shown.update(range(max(0, i - CONTEXT_LINES), min(len(lines), i + CONTEXT_LINES + 1)))
    return sorted(shown)


def _suspects(lines: tuple[str, ...]) -> list[tuple[int, str]]:
    """What the word check itself points at, for when the model has no answer.

    Values with a digit on a password line or the two after it, codes sent alone
    and password shapes. Order and item numbers elsewhere stay.
    """
    out: list[tuple[int, str]] = []
    for n, line in enumerate(lines):
        if any(_WORD.search(near) for near in lines[max(0, n - 2) : n + 1]):
            out += [(n, word) for word in _HAS_DIGIT.findall(line)]
        elif _CODE_ALONE.fullmatch(line):
            out.append((n, line.strip()))
        else:
            out += [(n, match.group()) for match in _SHAPE.finditer(line)]
    return out


@lru_cache(maxsize=4096)  # A chat is collected again on every run.
def _ask(lines: tuple[str, ...]) -> tuple[tuple[tuple[int, str], ...], bool]:
    """The line and exact text of each secret in ``lines``, and whether it was a guess."""
    data = "\n".join(f"[{n}] {line}" for n, line in enumerate(lines))
    prompt = PROMPT_PATH.read_text(encoding="utf-8").replace("{{lines}}", data)
    marks: list[tuple[int, str]] | None = None
    for max_tokens in (6000, 12000):
        # No ``parse``: its error would quote the reply, and so the password.
        body = stage_chat(
            "flat",
            [{"role": "user", "content": prompt}],
            get_settings(),
            max_tokens=max_tokens,
            reasoning={"effort": "low"},
            response_format={"type": "json_object"},
            timeout=60.0,
            error_cls=PasswordCheckError,
            label="password check",
        )
        try:
            marks = [
                (int(mark["line"]), str(mark["value"]).strip())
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
        if 0 <= n < len(lines) and MIN_CHARS <= len(value) <= MAX_CHARS and value in lines[n]
    )
    return found, guessed


def _without(value: Any, secrets: list[str]) -> Any:
    """``value`` with each secret removed from every string in it."""
    if isinstance(value, str):
        for secret in secrets:
            for form in dict.fromkeys((secret, html.escape(secret), html.escape(secret, False))):
                value = re.sub(rf"(?<!\w){re.escape(form)}(?!\w)", PASSWORD_REMOVED, value)
        return value
    if isinstance(value, dict):
        return {k: _without(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_without(v, secrets) for v in value]
    return value


def strip_passwords(records: Iterable[dict[str, Any]]) -> Removed:
    """Delete secrets from one conversation's messages, in place.

    ``records`` are provider messages, or stored rows with ``body_text`` and ``raw``.
    """
    records = list(records)
    lines: list[str] = []
    owner: list[int] = []
    for n, record in enumerate(records):
        own = _text(record).split("\n")
        lines += own
        owner += [n] * len(own)
    ask = _worth_asking(lines)
    if not ask:
        return Removed(0, False)
    if not stage_model(get_settings(), "flat"):
        logger.warning("password check skipped: no model is set for stage flat")
        return Removed(0, False)
    guess = False
    everywhere: set[str] = set()
    only_in: dict[int, set[str]] = {}
    for start in range(0, len(ask), LINES_PER_QUESTION):
        block = ask[start : start + LINES_PER_QUESTION]
        found, guessed = _ask(tuple(lines[i] for i in block))
        guess |= guessed and bool(found)
        for n, secret in found:
            if secret.isalpha():  # A plain word may be used elsewhere in the chat.
                only_in.setdefault(owner[block[n]], set()).add(secret)
            else:
                everywhere.add(secret)
    for n, record in enumerate(records):
        secrets = sorted(everywhere | only_in.get(n, set()), key=len, reverse=True)
        if not secrets:
            continue
        record.update(_without(record, secrets))
        left = _text(record)
        if any(re.search(rf"(?<!\w){re.escape(s)}(?!\w)", left) for s in secrets):
            # Formatting splits the value inside the HTML: keep the plain text only.
            raw = record["raw"] if "raw" in record else record
            for key in ("uniqueBody", "body"):
                if raw.get(key):
                    text = _without(html_to_text(str(raw[key].get("content") or "")), secrets)
                    raw[key] = {"contentType": "text", "content": text}
    return Removed(len(everywhere) + sum(map(len, only_in.values())), guess)
