"""Candidate product links by description (B4, #768).

ClickUp idea tasks, mail and Teams name a product by its description, not its
item number. This module scores such records against the item's own ClickUp
title and returns CANDIDATES with a confidence. A candidate never evidences a
stage, never feeds end-to-end or line completion, and carries no source text,
quote, source id or link (owner ruling 2026-12-13: users see the Brain, not
mailboxes or individual emails).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

EMIT = 0.5
STRONG = 0.75
WINDOW_BEFORE = timedelta(days=120)
MAX_PER_STAGE = 10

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


IDEA_SQL = """
SELECT DISTINCT ON (eo.object_key) s.title, e.occurred_at::date
FROM cmap.process_event e
JOIN cmap.process_event_object eo ON eo.event_id = e.id AND eo.object_type = 'task'
  AND eo.qualifier = 'subject'
JOIN cmap.source s ON s.origin = 'clickup' AND s.external_ref = eo.object_key
  AND s.retracted_at IS NULL AND s.kind = 'transcript'
WHERE e.retracted_at IS NULL AND e.activity ~* %(idea)s
  AND e.occurred_at::date BETWEEN %(lo)s AND %(hi)s
  AND NOT (eo.object_key = ANY(%(own)s))
  AND s.title ~* %(props)s
ORDER BY eo.object_key, e.occurred_at
"""
TALK_SQL = """
SELECT s.origin, s.title, s.effective_date, string_agg(c.text, ' ')
FROM cmap.source s
JOIN cmap.chunk c ON c.source_id = s.id
WHERE s.origin IN ('email', 'teams_chat') AND s.retracted_at IS NULL
  AND s.effective_date BETWEEN %(lo)s AND %(hi)s
  AND c.fts_simple @@ to_tsquery('simple', %(q)s)
GROUP BY s.id, s.origin, s.title, s.effective_date
LIMIT 300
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


def classify_talk(
    key: ProductKey, rows: list[tuple[Any, ...]]
) -> dict[str, list[dict]]:
    """Mail/Teams rows -> selection and QC candidates (no text kept)."""
    out: dict[str, list[dict[str, Any]]] = {"customer_selection": [], "qc": []}
    for origin, title, on, body in rows:
        body = body or ""
        conf, basis = score(key, title or "", body)
        if conf < EMIT:
            continue
        system = "mail" if origin == "email" else "teams"
        if QC_WORDS.search(body) or QC_WORDS.search(title or ""):
            out["qc"].append(_candidate(system, on, conf, basis + ["qc_wording"]))
        if SELECTION_WORDS.search(body) or SELECTION_WORDS.search(title or ""):
            out["customer_selection"].append(
                _candidate(system, on, conf, basis + ["selection_wording"])
            )
    return {k: rank(v) for k, v in out.items() if v}


def find_candidates(
    conn: Any, number: str, data: dict[str, Any]
) -> dict[str, list[dict]]:
    """Per-stage candidates for one item; empty when the item has no usable key."""
    titles = [
        r[0]
        for r in conn.execute(
            "SELECT title FROM cmap.source WHERE origin = 'clickup' AND retracted_at IS NULL "
            "AND external_ref = ANY(%(t)s) AND title IS NOT NULL",
            {"t": data.get("tasks") or []},
        ).fetchall()
    ]
    key = next((k for k in (product_key(t, number) for t in titles) if k), None)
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
    query = " | ".join(
        "&".join(re.findall(r"[a-z0-9]+", p)) for p in sorted(key.properties) if p
    )
    if query:
        talk = conn.execute(TALK_SQL, {"lo": lo, "hi": hi, "q": query}).fetchall()
        found.update(classify_talk(key, talk))
    return found
