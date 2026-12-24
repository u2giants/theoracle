"""Candidate product links by description (B4, #768).

ClickUp idea tasks, mail and Teams name a product by its description, not its
item number. This module scores such records against the item's own ClickUp
title and returns CANDIDATES with a confidence. A candidate never evidences a
stage, never feeds end-to-end or line completion, and carries no source text,
quote, source id or link (owner ruling 2026-12-13: users see the Brain, not
mailboxes or individual emails).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from psycopg.errors import QueryCanceled

from brain.visibility import source_visible_sql

logger = logging.getLogger(__name__)

EMIT = 0.5
STRONG = 0.75
WINDOW_BEFORE = timedelta(days=120)
MAX_PER_STAGE = 10
# Candidates are hints: a search slower than this is dropped, never waited for.
TALK_TIMEOUT = "6s"
TALK_RECORDS = 100

WORD = re.compile(r"[A-Za-z][A-Za-z'-]*")
SIZE = re.compile(r"\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?", re.I)
# Product-type words: what the product is, never who or what it shows.
TYPE_WORDS = frozenset(
    """
    canvas clock clocks shadowbox shadowboxes mdf block blocks box boxes die cut die-cut
    sign signs plaque plaques frame framed print prints acrylic organizer led leds molded
    wood wooden metal tin ornament ornaments mirror mug mugs puzzle tray stool lamp
    pillow rug wall decor storage bin bins shelf hook hooks magnet magnets
    """.split()
)
STOP = frozenset(
    """
    a an and or the of in on w with to for by at from is it its new set art vector cute
    pose design designs image images format mockup mockups x
    """.split()
)
# Postgres regex (\M = end of word); same steps as item_trace.CLICKUP_STATUS idea.
IDEA_ACTIVITY = r"^(design|status): (idea|new prod frmt idea|ideas\M)"
QC_WORDS = re.compile(r"\b(qc|aql|inspection|final random|quality control)\b", re.I)
SELECTION_WORDS = re.compile(
    r"\b(buyer|selected|selection|line review|picked|approved for|placement)\b", re.I
)
# "Name: text" and the clauses of a message: one line can cover several products.
SPEAKER = re.compile(r"^[^:\n]{1,80}: ")
CLAUSE = re.compile(r"(?<=[.!?;,])\s+|\s+(?:but|while|whereas)\s+", re.I)
# Words that open a sentence with a capital without naming anything.
OPENERS = frozenset(
    """
    we i you he she they it its this that these those yes no ok okay hi hello thanks thank
    please all both our your their the a an and or so but final buyer customer factory team
    selected approved picked passed failed selection placement inspection inspected qc aql
    now next then also
    """.split()
)
# "Now Elsa." turns to another product even without naming its kind.
TURN = re.compile(r"\s*(?:now|next|then|moving on to|on to|as for|regarding)\b", re.I)
NO_MATCH: tuple[float, list[str]] = (0.0, [])
# Candidates go to any employee, so only records every employee may see count.
VISIBLE, _ = source_visible_sql("s")
EVENT_VISIBLE, _ = source_visible_sql("es")


@dataclass(frozen=True)
class ProductKey:
    licensor: frozenset[str]
    properties: frozenset[str]
    types: frozenset[str]
    size: str | None
    words: frozenset[str]


def _norm_size(text: str) -> str | None:
    m = SIZE.search(text)
    return re.sub(r"\s+", "", m.group(0)).lower() if m else None


def product_key(title: str, number: str) -> ProductKey | None:
    """Key from the item's own ClickUp title, e.g. 'N Star Wars die-cut MDF block Grogu 6x5"'.

    The leading capitalized run is the licensor; later capitalized words that
    are not product types are the property or character.
    """
    text = re.sub(re.escape(number), " ", title, flags=re.I)
    tokens = WORD.findall(SIZE.sub(" ", text))
    licensor: list[str] = []
    properties: list[str] = []
    leading = True
    for tok in tokens:
        low = tok.lower()
        capital = tok[0].isupper()
        if leading and capital and low not in TYPE_WORDS:
            licensor.append(low)
            continue
        leading = False
        if capital and low not in TYPE_WORDS and low not in STOP and len(low) > 2:
            properties.append(low)
    if not properties:
        return None
    words = {t.lower() for t in tokens} - STOP
    return ProductKey(
        licensor=frozenset(licensor),
        properties=frozenset(properties),
        types=frozenset(t.lower() for t in tokens if t.lower() in TYPE_WORDS),
        size=_norm_size(text),
        words=frozenset(words),
    )


def score(key: ProductKey, title: str, body: str = "") -> tuple[float, list[str]]:
    """Confidence 0-1 that a record describes this product, and why.

    A shared property or character word is required; everything else adds.
    ``body`` adds presence checks only (type, size) and never the overlap.
    """
    words = {w.lower() for w in WORD.findall(title)} - STOP
    body_words = {w.lower() for w in WORD.findall(body)}
    all_words = words | body_words
    if not key.properties & all_words:
        return 0.0, []
    basis = ["property"]
    total = 0.2
    if key.licensor and key.licensor <= all_words:
        total += 0.1
        basis.append("licensor")
    if key.types & all_words:
        total += 0.35
        basis.append("product_type")
    if key.size and key.size in {_norm_size(title), _norm_size(body)}:
        total += 0.15
        basis.append("size")
    union = key.words | words
    if union:
        overlap = len(key.words & words) / len(union)
        if overlap:
            total += 0.3 * overlap
            basis.append("description_overlap")
    return round(min(total, 1.0), 2), basis


def _candidate(
    system: str, on: date | None, conf: float, basis: list[str]
) -> dict[str, Any]:
    return {
        "source_system": system,
        "date": on.isoformat() if on else None,
        "confidence": conf,
        "strength": "strong_candidate" if conf >= STRONG else "candidate",
        "basis": basis,
    }


def rank(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = sorted(rows, key=lambda r: (-r["confidence"], r["date"] or ""))
    return rows[:MAX_PER_STAGE]


IDEA_SQL = f"""
SELECT DISTINCT ON (eo.object_key) s.title, e.occurred_at::date
FROM cmap.process_event e
JOIN cmap.process_event_object eo ON eo.event_id = e.id AND eo.object_type = 'task'
  AND eo.qualifier = 'subject'
JOIN cmap.source s ON s.origin = 'clickup' AND s.external_ref = eo.object_key
  AND {VISIBLE} AND s.kind = 'transcript'
WHERE e.retracted_at IS NULL AND e.activity ~* %(idea)s
  AND EXISTS (SELECT 1 FROM cmap.source es WHERE es.id = e.source_id AND {EVENT_VISIBLE})
  AND e.occurred_at::date BETWEEN %(lo)s AND %(hi)s
  AND NOT (eo.object_key = ANY(%(own)s))
  AND s.title ~* %(props)s
ORDER BY eo.object_key, e.occurred_at
"""
# The best records: those naming every word of the product's kind first, then
# the latest. Of each, the passages naming the product and the one after
# (a reply may not repeat the name). Ranking by ts_rank would read every stored
# match in full, which took a minute for a popular character.
TALK_SQL = f"""
WITH hits AS (
  SELECT c.source_id, array_agg(c.ordinal ORDER BY c.ordinal) AS ordinals
  FROM cmap.chunk c
  WHERE c.fts_simple @@ to_tsquery('simple', %(q)s)
  GROUP BY c.source_id
), exact AS (
  SELECT DISTINCT c.source_id FROM cmap.chunk c
  WHERE c.fts_simple @@ to_tsquery('simple', %(exact)s)
), matched AS (
  SELECT s.id, s.origin, s.title, s.effective_date, h.ordinals
  FROM hits h
  JOIN cmap.source s ON s.id = h.source_id
  LEFT JOIN exact e ON e.source_id = s.id
  WHERE s.origin IN ('email', 'teams_chat') AND {VISIBLE}
    AND s.effective_date BETWEEN %(lo)s AND %(hi)s
  ORDER BY (e.source_id IS NULL), s.effective_date DESC, s.id
  LIMIT {TALK_RECORDS}
), picked AS (
  SELECT DISTINCT m.id, n + step AS ordinal
  FROM matched m, unnest(m.ordinals[1:20]) n, generate_series(0, 1) step
)
SELECT m.origin, m.title, m.effective_date,
       array_agg(c.text ORDER BY c.ordinal), array_agg(c.ordinal ORDER BY c.ordinal),
       m.id
FROM matched m
JOIN picked p ON p.id = m.id
JOIN cmap.chunk c ON c.source_id = p.id AND c.ordinal = p.ordinal
GROUP BY m.id, m.origin, m.title, m.effective_date
"""


def window(data: dict[str, Any]) -> tuple[date, date] | None:
    """From 120 days before the item's first event to its first order line."""
    dates = [e["at"].date() for e in data.get("events", []) if e.get("at")]
    if not dates:
        return None
    orders = [
        e["at"].date()
        for e in data.get("events", [])
        if e.get("at") and e.get("activity") == "Sales order line entered"
    ]
    lo = min(dates) - WINDOW_BEFORE
    hi = min(orders) if orders else max(dates)
    return lo, hi


def _clauses(key: ProductKey, passages: list[str | None]) -> list[str | None]:
    """Clauses in order; None marks passages left out between two others."""
    out: list[str | None] = []
    for passage in passages:
        if passage is None:
            out.append(None)
            continue
        for line in (passage or "").splitlines():
            speaker = SPEAKER.match(line)
            if speaker and not (
                QC_WORDS.search(speaker.group())
                or SELECTION_WORDS.search(speaker.group())
                # "Grogu MDF block: passed" opens with a product, not a person.
                or {w.lower() for w in WORD.findall(speaker.group())}
                & (TYPE_WORDS | key.properties)
            ):
                line = line[speaker.end() :]
            out += [part for part in CLAUSE.split(line) if part.strip()]
    return out


def _follow(
    key: ProductKey, clause: str, context: tuple[float, list[str]]
) -> tuple[tuple[float, list[str]], tuple[float, list[str]]]:
    """(this clause's match, the context the next clause inherits).

    "We selected it" is about the product named before it; a clause naming
    another product or kind of product is not, and ends that context.
    """
    tokens = WORD.findall(clause)
    types = {t.lower() for t in tokens} & TYPE_WORDS
    if types and not types & key.types:
        return NO_MATCH, NO_MATCH
    own = score(key, clause)
    if own[0]:
        best = max(own, context, key=lambda m: m[0])
        return best, best
    known = key.words | key.licensor | TYPE_WORDS | STOP
    names = [
        t
        for i, t in enumerate(tokens)
        if t[0].isupper()
        and t.lower() not in known
        and not (t.lower() in OPENERS and (i == 0 or t.isupper()))
    ]
    if names:
        return NO_MATCH, NO_MATCH if types or TURN.match(clause) else context
    return context, context


def classify_talk(
    key: ProductKey,
    rows: list[tuple[Any, ...]],
    *,
    selection_through: date | None = None,
) -> dict[str, list[dict]]:
    """Mail/Teams rows -> selection and QC candidates (no text kept).

    Each row holds its passages in order. Wording counts only in a clause about
    this product. A buyer selects before ordering, so ``selection_through``
    bounds that stage alone; inspections come after the order.
    """
    stages = {
        "customer_selection": (SELECTION_WORDS, "selection_wording"),
        "qc": (QC_WORDS, "qc_wording"),
    }
    out: dict[str, list[dict[str, Any]]] = {stage: [] for stage in stages}
    for origin, title, on, passages, *_ in rows:
        context = score(key, title or "")
        best = {
            stage: context if words.search(title or "") else NO_MATCH
            for stage, (words, _) in stages.items()
        }
        for clause in _clauses(key, passages):
            if clause is None:
                context = NO_MATCH
                continue
            match, context = _follow(key, clause, context)
            for stage, (words, _) in stages.items():
                if match[0] > best[stage][0] and words.search(clause):
                    best[stage] = match
        system = "mail" if origin == "email" else "teams"
        for stage, (_, wording) in stages.items():
            conf, basis = best[stage]
            late = selection_through and on and on > selection_through
            if conf < EMIT or (stage == "customer_selection" and late):
                continue
            out[stage].append(_candidate(system, on, conf, [*basis, wording]))
    return {k: rank(v) for k, v in out.items() if v}


def _best_key(titles: list[str], number: str) -> ProductKey | None:
    """The most detailed key among the item's own task titles."""
    keys = [k for k in (product_key(t, number) for t in sorted(titles)) if k]
    return max(
        keys,
        key=lambda k: (bool(k.types), k.size is not None, len(k.properties)),
        default=None,
    )


def _talk(conn: Any, params: dict[str, Any]) -> list[tuple[Any, ...]] | None:
    """Mail and Teams rows; None when the search runs past its limit."""
    try:
        with conn.transaction():
            limit = conn.execute("SELECT current_setting('statement_timeout')").fetchone()
            conn.execute(f"SET LOCAL statement_timeout = '{TALK_TIMEOUT}'")
            rows = conn.execute(TALK_SQL, params).fetchall()
            conn.execute("SELECT set_config('statement_timeout', %s, true)", limit)
    except QueryCanceled:
        logger.warning("item candidate search timed out")
        return None
    return [
        (
            origin,
            title,
            on,
            [
                part
                for before, at, text in zip(
                    [-1, *ordinals[:-1]], ordinals, texts, strict=True
                )
                for part in ([None, text] if at - before > 1 else [text])
            ],
            source,
        )
        for origin, title, on, texts, ordinals, source in rows
    ]


def find_candidates(
    conn: Any, number: str, data: dict[str, Any]
) -> dict[str, list[dict]]:
    """Per-stage candidates for one item; empty when the item has no usable key."""
    titles = [
        r[0]
        for r in conn.execute(
            f"SELECT s.title FROM cmap.source s WHERE s.origin = 'clickup' AND {VISIBLE} "
            "AND s.external_ref = ANY(%(t)s) AND s.title IS NOT NULL "
            # The task itself: a file name ("Before & After.pdf") describes nothing.
            "AND s.kind = 'transcript'",
            {"t": data.get("tasks") or []},
        ).fetchall()
    ]
    key = _best_key(titles, number)
    span = window(data)
    if key is None or span is None:
        return {}
    lo, hi = span
    props = "|".join(re.escape(p) for p in sorted(key.properties))
    found: dict[str, list[dict[str, Any]]] = {}
    ideas = []
    for title, on in conn.execute(
        IDEA_SQL,
        {
            "idea": IDEA_ACTIVITY,
            "lo": lo,
            "hi": hi,
            "own": data.get("tasks") or [],
            "props": rf"\m({props})\M",
        },
    ).fetchall():
        conf, basis = score(key, title or "")
        if conf >= EMIT:
            ideas.append(_candidate("clickup", on, conf, basis))
    if ideas:
        found["idea"] = rank(ideas)
    names, kinds = (
        ["&".join(re.findall(r"[a-z0-9]+", w)) for w in sorted(group)]
        for group in (key.properties, key.types)
    )
    named = f"({' | '.join(names)})"
    params = {
        "lo": lo,
        "hi": max(hi, date.today()),
        "q": f"{named} & ({' | '.join(kinds)})" if kinds else named,
        "exact": " & ".join([named, *kinds]),
    }
    talk = _talk(conn, params)
    # A reply may name the character alone, its subject the product. A popular
    # character has too many of those to search, and enough records without.
    if kinds and talk is not None and len(talk) < TALK_RECORDS:
        known = {row[4] for row in talk}
        wider = _talk(conn, {**params, "q": named}) or []
        talk += [row for row in wider if row[4] not in known]
    found.update(classify_talk(key, talk or [], selection_through=hi))
    return found
