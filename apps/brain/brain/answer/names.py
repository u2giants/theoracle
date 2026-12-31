"""An answer may name who said something, unless the words blame somebody.

Owner ruling, Albert, 2026-12-31 (Q246): "yes, as long is it's not a comment that
blames someone else for something. if so, the sayer's name has to be stripped."

A decision model is asked, once for each colleague a sentence of the answer or its
sources name (also as the shown speaker of a source), whether that person blames somebody
there. Yes, unsure or no reply: the whole answer says "a colleague" instead. Other
sentences may tell who that colleague is, so the name goes everywhere. When the question
itself names the person, "a colleague" would hide nobody, so only that sentence is left
out, and the note about it does not say why.
Rules: docs/answer-names.md.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass
from typing import Any

from brain.config import Settings
from brain.decisions import decision_model, post_decision
from brain.lang import detect_language
from brain.llm import strip_endpoint_prefix
from brain.seats import stage_model

logger = logging.getLogger(__name__)

STAGE = "answer_names"
TIMEOUT_S = 5.0
# For all questions of one answer together: a call is tried twice, on two models.
STEP_S = 12.0
WORKERS = 8
# The tested models, and from which probability of blame on the name goes
# (evals/bakeoffs/2026-12-31-who-blames.md). Another model or wording needs a new test.
HIDE_FROM = {"google/gemini-decision-2": 0.15, "liquid/d1.3-ultra": 0.2}
BLAME_LEFT_OUT = "A detail was left out that Oracle does not pass on."

_ASK = (
    "Does {name}, in this TEXT, blame, criticize or complain about another person, team or "
    "company? The SOURCES show the original words."
)
_CRITERIA = {
    "blames": (
        "{name} says or passes on that somebody else did something wrong, forgot it, was late, "
        "careless, unhelpful or at fault, or complains about somebody, also in polite or "
        "indirect words."
    ),
    "no_blame": (
        "{name} states a fact, a decision, a plan, a request, a rule or a question about the "
        "work, says how a sample, drawing or product must be corrected without faulting "
        "anybody for it, owns up to a mistake of their own, or is only mentioned, for example as the one "
        "who does a job or as the one who is blamed."
    ),
}

# "Ana Diaz: ", after the date of a note: "9.1.2026 Ana: ", and "From: Ana Diaz <".
_SENDER = re.compile(
    r"^[ \t*]*(?:From|发件人)[:：][ \t]*([^\W\d][^<\n\[(@]{1,40}?)[ \t]*(?:[<\[(]|$)|"
    r"^[ \t*]*(?:\d{1,4}[./-]\d{1,2}(?:[./-]\d{2,4})?[ \t]*[-–]?[ \t]*)?"
    r"([A-Z][\w'’-]+(?:[ \t]+[A-Z][\w'’-]+){0,2})[ \t]*[:：]",
    re.MULTILINE,
)
_MARKER = re.compile(r"\[(\d+)\]")
_LEADS_IN = re.compile(r"^\s*#|:\**\s*(?:\[\d+\]\s*)*$")
_LISTED = re.compile(r"\s*(?:[-*+|]\s|\|\S|\d+[.)]\s)")
_PRONOUN = re.compile(r"\b(?:he|she|they|him|her|his|their|them)\b|[他她]", re.I)
# Chinese writes no space beside a name.
_LETTER = r"[^\W\u4e00-\u9fff]"
# "Ana Diaz, the buyer," and "Ana Diaz (buyer)": the job would tell the name.
_JOB = (
    r"(?:\s*\([^()\n]{1,60}\)|,\s+(?:the|our|POP['’]s)\s[^,.;:\n]{2,60}(?=[,.;:]),?)?"
)


@dataclass(frozen=True)
class Colleague:
    """One person, and everything an answer may call them."""

    name: str
    pattern: re.Pattern[str]


def colleague(name: str, email: str = "") -> Colleague | None:
    """How ``name`` can stand in an answer: whole, turned round, one part, or by mail."""
    parts = [part for part in re.split(r"[\s,]+", name.strip()) if part]
    if not parts or not any(len(part) > 1 for part in parts):
        return None
    forms = {" ".join(parts), f"{parts[-1]}, {' '.join(parts[:-1])}"}
    forms.add(f"{parts[0]} {parts[-1]}")
    # A part in small letters is a word: "ai test account" is a login, not a person.
    forms |= {
        part
        for part in (parts[0], parts[-1])
        if len(part) > 2 and not part[0].islower()
    }
    if len(parts) > 1 and "-" in name:
        # "Example Mills-Ana Diaz": the firm and the person also stand alone.
        forms |= {side.strip() for side in name.split("-") if len(side.split()) > 1}
    if "@" in email:
        forms.add(email)
    # Longest first, so that "Ana Diaz" is not left as "a colleague Diaz".
    either = "|".join(
        re.escape(form) for form in sorted(forms, key=len, reverse=True) if form
    )
    return Colleague(
        " ".join(parts),
        re.compile(
            rf"(?<!{_LETTER})(?<![@.-])(?:{either})(?!{_LETTER}|@|-[A-Za-z0-9])"
        ),
    )


def colleagues(
    conn: Any, citations: Iterable[dict[str, Any]], passages: Iterable[str]
) -> list[Colleague]:
    """Everyone who works or worked here, and whoever speaks in a cited passage.

    The second part adds people outside the company and short names ("Liz").
    """
    found = {
        str(name).casefold(): colleague(str(name), str(email or ""))
        for name, email in conn.execute(
            "SELECT name, email FROM public.employees WHERE name IS NOT NULL"
        ).fetchall()
    }
    spoke = [a or b for text in passages for a, b in _SENDER.findall(text)]
    for speaker in filter(None, [*map(_speaker, citations), *spoke]):
        if not any(
            person and person.pattern.fullmatch(speaker) for person in found.values()
        ):
            found[speaker.casefold()] = colleague(speaker)
    return [person for person in found.values() if person]


def _speaker(cite: dict[str, Any]) -> str:
    locator = cite.get("locator")
    speaker = locator.get("speaker") if isinstance(locator, dict) else None
    return speaker.strip() if isinstance(speaker, str) else ""


def _asked_about(
    slices: list[tuple[str, str]],
    citations: list[dict[str, Any]],
    people: list[Colleague],
) -> list[tuple[int, Colleague, str]]:
    """``(place, person, text)`` for every person a sentence may quote."""
    out: list[tuple[int, Colleague, str]] = []
    lead = before = ""
    new_line = True
    for index, (sentence, separator) in enumerate(slices):
        if not sentence.strip():
            continue
        if new_line and not _LISTED.match(sentence):
            lead = ""
        # What a list stands under, and whom "she" means.
        above = [lead] if lead else []
        if before and before != lead and _PRONOUN.search(sentence):
            above.append(before)
        cites = [
            citations[number - 1]
            for number in dict.fromkeys(map(int, _MARKER.findall(sentence)))
            if 1 <= number <= len(citations)
        ]
        sources = "\n\n".join(
            (f"{_speaker(cite)}: " if _speaker(cite) else "")
            + str(cite.get("quote") or "")
            for cite in cites
        )
        earlier = (
            f"EARLIER:\n{_MARKER.sub('', chr(10).join(above))}\n\n" if above else ""
        )
        text = f"{earlier}TEXT:\n{_MARKER.sub('', sentence)}\n\nSOURCES:\n{sources or '(none)'}"
        speakers = {_speaker(cite).casefold() for cite in cites}
        out += [
            (index, person, text)
            for person in people
            if person.name.casefold() in speakers
            or any(person.pattern.search(part) for part in (*above, sentence, sources))
        ]
        if _LEADS_IN.search(sentence):
            lead = sentence
        before, new_line = sentence, "\n" in separator
    return out


def _same_words(person: Colleague, other: Colleague) -> bool:
    """Whether two names share a part: "Liz" may be hidden where "Liz Ames" stays."""
    parts = [
        {p for p in re.split(r"[\W_]+", who.name.casefold()) if len(p) > 2}
        for who in (person, other)
    ]
    return bool(parts[0] & parts[1])


def _models(settings: Settings) -> list[str]:
    """The tested models that are set: the one that matches names, then the usual one."""
    seated = (stage_model(settings, "resolve_match"), decision_model(settings))
    names = [strip_endpoint_prefix(model) for model in seated if model]
    return [model for model in dict.fromkeys(names) if model in HIDE_FROM]


def blames(
    name: str,
    text: str,
    models: list[str],
    settings: Settings,
    until: float = float("inf"),
) -> bool:
    """Whether ``name`` may blame somebody in ``text``; True when it cannot be told."""
    criteria = {key: words.format(name=name) for key, words in _CRITERIA.items()}
    asked = {
        "type": "choice",
        "instructions": _ASK.format(name=name),
        "criteria": criteria,
    }
    for model in models:
        if (left := until - time.monotonic()) <= 0:
            break
        try:
            body = post_decision(
                text,
                {"blame": asked},
                settings=settings,
                timeout=min(TIMEOUT_S, left),
                label=STAGE,
                model=model,
            )
            chance = body["answers"]["blame"]["probabilities"]["blames"]
            if isinstance(chance, bool) or not isinstance(chance, int | float):
                raise ValueError("no probability")
            if not 0 <= chance <= 1:
                raise ValueError("no probability")
        except Exception as exc:  # noqa: BLE001 - the next model, else the name goes
            logger.warning("blame check failed on %s: %s", model, type(exc).__name__)
            continue
        return chance >= HIDE_FROM[model]
    return True


def _without(text: str, people: Iterable[Colleague]) -> str:
    """``text`` with each of ``people`` called "a colleague"."""
    word = "同事" if detect_language(text) == "zh" else "a colleague"

    def instead(found: re.Match[str]) -> str:
        opens = _opens(found.string[: found.start()])
        return word[0].upper() + word[1:] if opens else word

    for person in people:
        text = re.sub(f"{person.pattern.pattern}{_JOB}", instead, text)
    # A firm and its person side by side are one.
    return re.sub(
        r"\b(a colleague)(?:(?:['’]s)?[\s-]+(?:(?:of|from|at)\s+)?a colleague\b)+",
        r"\1",
        text,
        flags=re.I,
    )


def _opens(before: str) -> bool:
    """Whether a word after ``before`` starts a sentence or a list item."""
    plain = re.sub(r"[*_\"“>|\s]+$", "", before.rsplit("\n", 1)[-1])
    return not plain or bool(re.search(r"(?:[.!?]|\]|^\s*(?:[-+#]+|\d+[.)]))$", plain))


def _quote_without(quote: str, people: list[Colleague]) -> str:
    """The longest stretch of ``quote`` without the names: still word for word."""
    pieces = [quote]
    for person in people:
        pieces = [part for piece in pieces for part in person.pattern.split(piece)]
    return max(pieces, key=len).strip(" \t\r\n:,;-") if len(pieces) > 1 else quote


def hide_who_blames(
    question: str,
    result: dict[str, Any],
    settings: Settings,
    load: Callable[[list[dict[str, Any]]], list[Colleague]],
    split: Callable[[str], list[tuple[str, str]]],
    join: Callable[[list[tuple[str, str]], dict[int, str]], str],
    keep_cited: Callable[[str, list[dict[str, Any]]], tuple[str, list[dict[str, Any]]]],
    nothing_left: str,
) -> dict[str, Any]:
    """``result`` without the name of anybody who blames somebody else in it."""
    answer = str(result.get("answer_md") or "")
    citations = [
        cite for cite in result.get("citations") or [] if isinstance(cite, dict)
    ]
    unknowns = [str(item) for item in result.get("unknowns") or []]
    slices = split(answer)
    # The open points name people too, and cite nothing.
    people = load(citations)
    asked = _asked_about(
        [*slices, *((item, "\n") for item in unknowns)], citations, people
    )
    if not asked:
        return result
    models = _models(settings)
    started = time.monotonic()
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    said = [
        pool.submit(
            copy_context().run, blames, person.name, text, models, settings, started + STEP_S
        )
        for _index, person, text in asked
    ]
    done, late = wait(said, timeout=STEP_S)
    # Not a "with" block: that would wait for the calls still running.
    pool.shutdown(wait=False, cancel_futures=True)
    blaming = [
        item
        for item, reply in zip(asked, said, strict=True)
        if reply not in done or reply.result()
    ]
    logger.info(
        "names in the answer: asked=%d hidden=%d late=%d seconds=%.1f",
        len(asked),
        len(blaming),
        len(late),
        time.monotonic() - started,
    )
    if not blaming:
        return result
    named = {person.name: person for _index, person, _text in blaming}.values()
    hidden = [
        person for person in people if any(_same_words(person, who) for who in named)
    ]
    hidden = sorted({*hidden, *named}, key=lambda person: -len(person.name))
    told = {
        index for index, person, _text in blaming if person.pattern.search(question)
    }
    unknowns = [
        item for index, item in enumerate(unknowns, len(slices)) if index not in told
    ]
    if told:
        unknowns.append(BLAME_LEFT_OUT)
        left = {
            index: text for index, (text, _) in enumerate(slices) if index not in told
        }
        answer = join(slices, left)
    # The rest of what the person in the question said may keep the name.
    unsaid = [person for person in hidden if not person.pattern.search(question)]
    for cite in citations:
        cite["quote"] = _quote_without(str(cite.get("quote") or ""), hidden)
        if cite.get("title"):
            cite["title"] = _without(str(cite["title"]), hidden)
        if any(person.pattern.search(_speaker(cite)) for person in hidden):
            cite["locator"] = {
                k: v for k, v in cite["locator"].items() if k != "speaker"
            }
    answer, citations = keep_cited(_without(answer, unsaid).strip(), citations)
    if not answer:
        answer, result["answered"] = nothing_left, False
    result["answer_md"], result["citations"] = answer, citations
    result["unknowns"] = list(
        dict.fromkeys(_without(item, unsaid) for item in unknowns)
    )
    return result
