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

from brain.visibility import source_visible_sql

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
BUYER_REPLY = re.compile(
    r"^(?:the buyer |buyer |we |i )?selected (?:it|this|that)(?:[.!?]|$)", re.I
)
WORKSPACE_SOURCE, _ = source_visible_sql("s")
WORKSPACE_EVENT_SOURCE, _ = source_visible_sql("es")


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
  AND {WORKSPACE_SOURCE} AND s.kind = 'transcript'
WHERE e.retracted_at IS NULL AND e.activity ~* %(idea)s
  AND (e.source_id IS NULL OR EXISTS (
    SELECT 1 FROM cmap.source es WHERE es.id = e.source_id AND {WORKSPACE_EVENT_SOURCE}
  ))
  AND e.occurred_at::date BETWEEN %(lo)s AND %(hi)s
  AND NOT (eo.object_key = ANY(%(own)s))
  AND s.title ~* %(props)s
ORDER BY eo.object_key, e.occurred_at
"""
TALK_SQL = f"""
WITH matched AS (
  SELECT s.id, s.origin, s.title, s.effective_date
  FROM cmap.source s
  WHERE s.origin IN ('email', 'teams_chat') AND {WORKSPACE_SOURCE}
    AND s.effective_date BETWEEN %(lo)s AND %(hi)s
    AND (s.title ~* %(props)s OR EXISTS (
      SELECT 1 FROM cmap.chunk hit WHERE hit.source_id = s.id
        AND hit.fts_simple @@ to_tsquery('simple', %(q)s)
    ))
  LIMIT 300
)
SELECT s.origin, s.title, s.effective_date, array_agg(c.text ORDER BY c.ordinal)
FROM matched s JOIN cmap.chunk c ON c.source_id = s.id
GROUP BY s.id, s.origin, s.title, s.effective_date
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
    key: ProductKey, rows: list[tuple[Any, ...]], *, selection_through: date | None = None
) -> dict[str, list[dict]]:
    """Mail/Teams rows -> selection and QC candidates (no text kept)."""
    out: dict[str, list[dict[str, Any]]] = {"customer_selection": [], "qc": []}
    for origin, title, on, passages in rows:
        system = "mail" if origin == "email" else "teams"
        title = title or ""
        title_match = score(key, title)
        best = {
            "qc": title_match if QC_WORDS.search(title) else (0.0, []),
            "customer_selection": title_match if SELECTION_WORDS.search(title) else (0.0, []),
        }
        previous = title_match
        for passage in passages:
            # A packed passage can contain several messages about different products.
            for line in passage.splitlines():
                body = re.sub(r"^[^:\n]{1,80}: ", "", line)
                for statement in re.split(r"(?<=[.!?])\s+", body):
                    if not statement.strip():
                        continue
                    match = score(key, statement)
                    if QC_WORDS.search(statement) and match[0] > best["qc"][0]:
                        best["qc"] = match
                    if SELECTION_WORDS.search(statement):
                        selection = match
                        if BUYER_REPLY.match(statement):
                            selection = max(match, previous, key=lambda m: m[0])
                        if selection[0] > best["customer_selection"][0]:
                            best["customer_selection"] = selection
                    previous = match
        for stage, wording in (("qc", "qc_wording"), ("customer_selection", "selection_wording")):
            if stage == "customer_selection" and selection_through and on and on > selection_through:
                continue
            conf, basis = best[stage]
            if conf >= EMIT:
                out[stage].append(_candidate(system, on, conf, basis + [wording]))
    return {k: rank(v) for k, v in out.items() if v}


def find_candidates(
    conn: Any, number: str, data: dict[str, Any]
) -> dict[str, list[dict]]:
    """Per-stage candidates for one item; empty when the item has no usable key."""
    tasks = data.get("tasks") or []
    span = window(data)
    if not tasks or span is None:
        return {}
    titles = [
        r[0]
        for r in conn.execute(
            f"SELECT title FROM cmap.source s WHERE origin = 'clickup' AND {WORKSPACE_SOURCE} "
            "AND external_ref = ANY(%(t)s) AND title IS NOT NULL",
            {"t": tasks},
        ).fetchall()
    ]
    key = next((k for k in (product_key(t, number) for t in titles) if k), None)
    if key is None:
        return {}
    lo, hi = span
    props = r"\m(" + "|".join(re.escape(p) for p in sorted(key.properties)) + r")\M"
    found: dict[str, list[dict[str, Any]]] = {}
    ideas = []
    for title, on in conn.execute(
        IDEA_SQL,
        {
            "idea": IDEA_ACTIVITY,
            "lo": lo,
            "hi": hi,
            "own": tasks,
            "props": props,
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
        # An inspection can arrive before the next recorded order milestone.
        talk = conn.execute(
            TALK_SQL, {"lo": lo, "hi": date.today(), "q": query, "props": props}
        ).fetchall()
        found.update(classify_talk(key, talk, selection_through=hi))
    return found
