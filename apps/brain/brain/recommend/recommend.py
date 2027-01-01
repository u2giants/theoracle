"""Recommendations with competing explanations (plan step 13).

Runs after ``communities``. Every bottleneck, complaint or contradiction finding
backed by at least two distinct sources in a level-1 report or the company
report gets one frontier call (``prompts/recommend.md``) that returns the
problem, 2-4 competing explanations (one is always "the data is incomplete"),
3-5 options (one is always "no change") and one reversible experiment.
Recommendations whose ``problem`` is a cosine >= 0.9 match of one already
stored (any status, so a rejected card is never re-proposed) are dropped.

#520 I3: every option and the experiment cite the sources that suggest them,
and a card is linked to the weak point (``cmap.insight``) it would solve. One
weak point has one card: a later card for it is merged into the first.

#2263: a card keeps the ids of every source its finding came from. While one of
them cannot be read by everyone, its words are not shown, compared or sent to
the model.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import psycopg

from brain.answer.context_fit import _cosine, _fit
from brain.config import Settings, get_settings
from brain.constitution import framing_block
from brain.db import LIVE_SOURCE_SQL, get_pool
from brain.embed import embed_texts
from brain.metrics import load_metrics
from brain.recommend.follow_up import card_shown_sql
from brain.resolve.resolve import FrontierCapReached, _Frontier
from brain.visibility import written_from_visible_sql

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "recommend.md"

FINDING_KINDS = ("bottleneck", "complaint", "contradiction")
MIN_SOURCES = 2
DEDUPE_COSINE = 0.9
MAX_QUOTES = 20
MAX_INSIGHTS = 12
MIN_EXPLANATIONS = 2
MAX_EXPLANATIONS = 4
MIN_OPTIONS = 3
MAX_OPTIONS = 5
EFFORTS = ("low", "med", "high")
DEFAULT_REVIEW_DAYS = 30
MAX_REVIEW_DAYS = 365

INCOMPLETE_DEFAULT = (
    "The data is incomplete: the sources may not show every case, so the "
    "pattern could be smaller or larger than it looks."
)
NO_CHANGE_DEFAULT = (
    "No change: keep the current process and keep watching whether the problem "
    "recurs in new sources."
)
MEASURE_FIRST = "the metric must be measured first"
UNMEASURED = "an unmeasured amount"

_NUMBER = r"\d+(?:[.,]\d+)*"
_RANGE = rf"(?:{_NUMBER}\s*(?:-|–|to|(?:out\s+)?of)\s*)?"
_PERCENT = re.compile(
    rf"[-+~]?{_RANGE}{_NUMBER}\s*(?:%|percent\b|per\s+cent\b)", re.IGNORECASE
)
_MONEY = re.compile(
    r"[$€£]\s?\d[\d,.]*(?:\s?(?:k|m|bn|million|thousand)\b)?", re.IGNORECASE
)
# A measured count or time span: "3-5 business days", "12 of 40 late orders".
# Section numbers ("4.2") and node ids ("n1") are not measurements. Up to two
# describing words may sit before the unit, but not a joining word: "PO 4512
# for orders" counts nothing.
_UNIT = (
    r"(?:days?|hours?|hrs?|weeks?|months?|years?|minutes?|mins?|"
    r"units?|pieces?|pcs|orders?)"
)
_COUNT = re.compile(
    rf"\b{_RANGE}{_NUMBER}(?:[\s-]*"
    r"(?:(?!(?:a|an|and|are|as|at|by|for|from|had|has|in|is|of|on|or|per|says?|"
    r"the|to|was|were|with)\b)[a-z]+[\s-]+){0,2}"
    rf"{_UNIT}|\s*(?:times|x|k))\b",
    re.IGNORECASE,
)
# "a 21-day delay": the count describes the next word.
_COUNT_ADJECTIVE = re.compile(
    rf"\b(an?\s+)?{_RANGE}{_NUMBER}-(?:[a-z]+-)?{_UNIT}(?=\s+[a-z])", re.IGNORECASE
)


_YEAR = re.compile(r"(?:19|20)\d\d")
# A source may spell out what the answer writes in digits ("two weeks").
_NUMBER_WORDS = {
    word: str(value)
    for value, word in enumerate(
        "one two three four five six seven eight nine ten eleven twelve".split(), 1
    )
}
_SPELLED = re.compile(rf"\b(?:{'|'.join(_NUMBER_WORDS)})\b", re.IGNORECASE)


def _figures(text: str) -> set[str]:
    """The numbers written in one text: "1,200 of 3.0" -> {"1200", "3"}."""
    found = set()
    for raw in re.findall(_NUMBER, text):
        whole, dot, decimals = raw.replace(",", "").partition(".")
        decimals = decimals.rstrip("0")
        found.add(whole + (dot + decimals if decimals else ""))
    return found


def _amounts(text: str) -> set[str]:
    """Money compared with its scale: "$5k" is "5k", never "$5 million"."""
    found = set()
    for match in _MONEY.finditer(text):
        scale = re.search(r"(k|thousand|m|million|bn)$", match.group(), re.IGNORECASE)
        letter = scale.group().lower() if scale else ""
        letter = {"thousand": "k", "million": "m"}.get(letter, letter)
        found |= {figure + letter for figure in _figures(match.group())}
    return found


def _has_numbers(texts: list[str]) -> bool:
    """True when any evidence text carries a measured count, time or amount.

    A lone "2026" may be a date, so on its own it proves no measurement;
    "2,000" is never a date."""
    return any(
        pattern is not _COUNT
        or any(not _YEAR.fullmatch(raw) for raw in re.findall(_NUMBER, match.group()))
        for text in texts
        for pattern in (_PERCENT, _MONEY, _COUNT)
        for match in pattern.finditer(text)
    )


def _scrub(text: str) -> str:
    """Remove invented percentages and money amounts from one text."""
    text = _PERCENT.sub(UNMEASURED, text)
    return _MONEY.sub(UNMEASURED, text)


def _scrub_claim(text: str, evidence: list[str]) -> str:
    """Remove each figure from a statement of fact that its evidence lacks.

    The numbers are compared, not the wording around them (#2111). A percentage
    or money amount must be one in the evidence too: "PO 40" does not prove 40%.
    Not used on what we propose to do: "try it for 4 weeks" is a plan, not a
    measurement."""
    source = "\n".join(evidence)

    percents = _figures(" ".join(m.group() for m in _PERCENT.finditer(source)))
    spelled = {_NUMBER_WORDS[word.lower()] for word in _SPELLED.findall(source)}
    counts = _figures(source) | spelled

    def drop(pattern: re.Pattern[str], allowed: set[str], text: str) -> str:
        def one(match: re.Match[str]) -> str:
            read = _amounts if pattern is _MONEY else _figures
            if read(match.group()) <= allowed:
                return match.group()
            if pattern is not _COUNT_ADJECTIVE:
                return UNMEASURED
            return "an unmeasured" if match.group(1) else "unmeasured"

        return pattern.sub(one, text)

    text = drop(_PERCENT, percents, text)
    text = drop(_MONEY, _amounts(source), text)
    return drop(_COUNT, counts, drop(_COUNT_ADJECTIVE, counts, text))


def _source_ids(raw: Any, valid: set[str]) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        value = str(item)
        if value in valid and value not in out:
            out.append(value)
    return out


def _explanations(raw: Any, valid_sources: set[str]) -> list[dict[str, Any]]:
    """2-4 hypotheses; exactly one says the data is incomplete."""
    items: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        hypothesis = str(item.get("hypothesis") or "").strip()
        if not hypothesis:
            continue
        items.append(
            {
                "hypothesis": hypothesis,
                "support": _source_ids(item.get("support"), valid_sources),
                "against": _source_ids(item.get("against"), valid_sources),
            }
        )
    incomplete = [item for item in items if "incomplete" in item["hypothesis"].lower()]
    others = [item for item in items if item not in incomplete]
    keep = incomplete[:1] or [
        {"hypothesis": INCOMPLETE_DEFAULT, "support": [], "against": []}
    ]
    return others[: MAX_EXPLANATIONS - 1] + keep


def _options(raw: Any, valid_sources: set[str]) -> list[dict[str, Any]]:
    """3-5 options; exactly one is "no change".

    A change that cites no source is dropped. Changing nothing proposes
    nothing, so it rests on the sources that show the problem.
    """
    items: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("option") or "").strip()
        if not text:
            continue
        effort = str(item.get("effort") or "med").strip().lower()
        no_change = bool(item.get("includes_no_change")) or text.lower().startswith(
            "no change"
        )
        items.append(
            {
                "option": text,
                "effort": effort if effort in EFFORTS else "med",
                "risk": str(item.get("risk") or "").strip(),
                "includes_no_change": no_change,
                "support": _source_ids(item.get("support"), valid_sources),
            }
        )
    keep = [item for item in items if item["includes_no_change"]][:1] or [
        {
            "option": NO_CHANGE_DEFAULT,
            "effort": "low",
            "risk": "",
            "includes_no_change": True,
            "support": [],
        }
    ]
    keep[0]["support"] = keep[0]["support"] or sorted(valid_sources)
    changes = [i for i in items if i["support"] and not i["includes_no_change"]]
    return changes[: MAX_OPTIONS - 1] + keep


def _experiment(
    raw: Any, numbers_in_data: bool, valid_sources: set[str] | None = None
) -> dict[str, Any]:
    experiment = raw if isinstance(raw, dict) else {}
    try:
        review_days = int(experiment.get("review_after_days") or DEFAULT_REVIEW_DAYS)
    except (TypeError, ValueError, OverflowError):
        review_days = DEFAULT_REVIEW_DAYS
    if not 1 <= review_days <= MAX_REVIEW_DAYS:
        review_days = DEFAULT_REVIEW_DAYS
    metric = str(experiment.get("metric") or "").strip()
    baseline_needed = bool(experiment.get("baseline_needed", True))
    if not numbers_in_data:
        baseline_needed = True
        if MEASURE_FIRST not in metric.lower():
            metric = (
                f"{metric} ({MEASURE_FIRST})" if metric else MEASURE_FIRST.capitalize()
            )
    return {
        "change": str(experiment.get("change") or "").strip(),
        "metric": metric,
        "baseline_needed": baseline_needed,
        "review_after_days": review_days,
        "owner_role": str(experiment.get("owner_role") or "").strip(),
        "support": _source_ids(experiment.get("support"), valid_sources or set()),
    }


def _normalise(
    result: dict[str, Any], valid_sources: set[str], evidence: list[str]
) -> dict[str, Any] | None:
    """Coerce the model answer into the ``cmap.recommendation`` columns.

    The plan's shape rules are enforced in code, not only in the prompt: one
    explanation is "the data is incomplete", one option is "no change", and a
    figure stated as fact survives only when the evidence shows it. When the
    evidence has no numbers no percentage or money figure survives anywhere
    and the experiment says the metric must be measured first.
    """
    problem = str(result.get("problem") or "").strip()
    if not problem:
        return None
    explanations = _explanations(result.get("explanations"), valid_sources)
    options = _options(result.get("options"), valid_sources)
    if len(explanations) < MIN_EXPLANATIONS or len(options) < MIN_OPTIONS:
        return None
    numbers_in_data = _has_numbers(evidence)
    experiment = _experiment(result.get("experiment"), numbers_in_data, valid_sources)
    problem = _scrub_claim(problem, evidence)
    for item in explanations:
        item["hypothesis"] = _scrub_claim(item["hypothesis"], evidence)
    for item in options:
        item["risk"] = _scrub_claim(item["risk"], evidence)
    if not numbers_in_data:
        for item in options:
            item["option"] = _scrub(item["option"])
        experiment["change"] = _scrub(experiment["change"])
        experiment["metric"] = _scrub(experiment["metric"])
    return {
        "problem": problem,
        "explanations": explanations,
        "options": options,
        # Keep the card (#2349), but only suggest a trial with its own evidence.
        "experiment": experiment if experiment["support"] else {},
    }


def _candidates(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Qualifying findings from each active level-1 report and the company report.

    Reads the newest version per ``(level, function_id)`` (matching
    ``answer._load_reports``) rather than ``MAX(graph_version)`` across all
    levels, so an incomplete level-0-only build never hides the latest reports.
    """
    rows = conn.execute(
        "SELECT c.id, c.level, c.findings, c.entity_ids "
        "FROM cmap.community c "
        "WHERE c.level IN (1, 2) "
        "AND (c.level <> 1 OR c.function_id IS NULL OR EXISTS ("
        "  SELECT 1 FROM cmap.function f "
        "  JOIN cmap.entity_function ef ON ef.function_id = f.id "
        "  JOIN cmap.mention m ON m.entity_id = ef.entity_id "
        "  JOIN cmap.chunk ch ON ch.id = m.chunk_id "
        "  JOIN cmap.source s ON s.id = ch.source_id "
        f"  WHERE f.id = c.function_id AND f.active AND s.map_eligible AND {LIVE_SOURCE_SQL}"
        ")) "
        "AND c.graph_version = CASE "
        "  WHEN c.level = 1 AND c.function_id IS NULL THEN "
        "    (SELECT MAX(n.graph_version) FROM cmap.community n WHERE n.level IN (1, 2)) "
        "  ELSE "
        "    (SELECT MAX(n.graph_version) FROM cmap.community n "
        "     WHERE n.level = c.level "
        "     AND n.function_id IS NOT DISTINCT FROM c.function_id) "
        "END "
        "ORDER BY c.level DESC, c.title",
    ).fetchall()
    out: list[dict[str, Any]] = []
    for community_id, level, findings, entity_ids in rows:
        items = findings if isinstance(findings, list) else json.loads(findings or "[]")
        for finding in items:
            if not isinstance(finding, dict):
                continue
            if str(finding.get("kind") or "").strip().lower() not in FINDING_KINDS:
                continue
            sources = sorted({str(item) for item in finding.get("source_ids") or []})
            if len(sources) < MIN_SOURCES:
                continue
            if len(_titles(conn, sources)) != len(sources):
                continue
            out.append(
                {
                    "community_id": str(community_id),
                    "level": int(level),
                    "entity_ids": [str(item) for item in entity_ids or []],
                    "finding": finding,
                    "source_ids": sources,
                }
            )
    return out


def _quotes(
    conn: psycopg.Connection, candidate: dict[str, Any]
) -> list[dict[str, str]]:
    """Quotes behind one finding: its sources' mentions of the area's entities.

    Starts from the finding's few sources. Starting from the entities read every
    mention of the company report's 13,000+ and always timed out (#1297).
    """
    rows = conn.execute(
        "WITH passages AS MATERIALIZED ("
        " SELECT ch.id, s.id::text AS source_id, s.title FROM cmap.chunk ch "
        " JOIN cmap.source s ON s.id = ch.source_id "
        f" WHERE ch.source_id = ANY(%s::uuid[]) AND s.map_eligible AND {LIVE_SOURCE_SQL}"
        "), said AS MATERIALIZED ("
        " SELECT m.quote, m.entity_id, p.source_id, p.title FROM passages p "
        " JOIN cmap.mention m ON m.chunk_id = p.id WHERE m.entity_id IS NOT NULL"
        ") SELECT DISTINCT ON (quote) quote, source_id, title FROM said "
        "WHERE entity_id = ANY(%s::uuid[]) ORDER BY quote",
        (candidate["source_ids"], candidate["entity_ids"]),
    ).fetchall()
    picked: list[dict[str, str]] = []
    seen: set[str] = set()
    for quote, source_id, title in rows:
        if source_id not in seen:
            seen.add(source_id)
            picked.append(
                {"quote": str(quote), "source_id": source_id, "title": str(title)}
            )
    for quote, source_id, title in rows:
        if len(picked) >= MAX_QUOTES:
            break
        item = {"quote": str(quote), "source_id": source_id, "title": str(title)}
        if item not in picked:
            picked.append(item)
    return picked[:MAX_QUOTES]


def _titles(conn: psycopg.Connection, source_ids: list[str]) -> dict[str, str]:
    rows = conn.execute(
        f"SELECT s.id::text, s.title FROM cmap.source s "
        f"WHERE s.id = ANY(%s::uuid[]) AND s.map_eligible AND {LIVE_SOURCE_SQL}",
        (source_ids,),
    ).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def _context(
    candidate: dict[str, Any],
    quotes: list[dict[str, str]],
    titles: dict[str, str],
    frontier: _Frontier,
) -> str:
    finding = candidate["finding"]
    lines = [
        "FINDING:",
        f"[{finding.get('kind')}] {finding.get('text')} ({finding.get('stance', '')})",
        "SOURCES (cite these ids):",
    ]
    for source_id in candidate["source_ids"]:
        lines.append(f"- {source_id}: {titles.get(source_id, '(untitled)')}")
    lines.append("QUOTES:")
    for item in quotes:
        lines.append(f'- [{item["source_id"]}] "{item["quote"]}"')
    # Report titles and summaries can draw on sources outside this finding.
    context, cut = _fit(lines, frontier)
    if cut:
        logger.warning(
            "recommendation context hard-fitted under the token budget at a "
            "sentence boundary (#586); the cut is marked inside the context"
        )
    return context


def _insights(conn: psycopg.Connection, source_ids: list[str]) -> list[dict[str, str]]:
    """The weak points that share evidence with a finding, most shared first."""
    shown_sql, _ = written_from_visible_sql("i")
    rows = conn.execute(
        "SELECT i.id::text, i.title FROM cmap.insight i "
        f"WHERE i.resolved_at IS NULL AND {shown_sql} "
        "AND i.source_ids && %(ids)s::uuid[] "
        "ORDER BY (SELECT count(*) FROM unnest(i.source_ids) s "
        "          WHERE s = ANY(%(ids)s::uuid[])) DESC, i.score DESC, i.key LIMIT %(n)s",
        {"ids": source_ids, "n": MAX_INSIGHTS},
    ).fetchall()
    return [{"id": r[0], "title": str(r[1])} for r in rows]


def _metric_lines(metrics: list[dict[str, Any]]) -> list[str]:
    return [f"{m['name']} ({m['unit']}): {m['definition']}" for m in metrics]


def _link(
    conn: psycopg.Connection,
    rec_id: str,
    insight_id: str | None,
    source_ids: list[str],
    metric_id: str | None = None,
    finding: str | None = None,
) -> bool:
    """Add a finding's evidence to its card and tie the card to the weak point.

    True when the card was merged into the one that already covers that weak
    point. A card somebody has decided on is never merged away, and none is
    merged into a hidden card, where nobody would see it.
    """
    updated = conn.execute(
        "UPDATE cmap.recommendation SET source_ids = ARRAY("
        "SELECT DISTINCT s FROM unnest(source_ids || %s::uuid[]) s ORDER BY s), "
        "finding_keys = ARRAY(SELECT DISTINCT k FROM unnest(array_append("
        "finding_keys, cmap.passage_key(lower(btrim(%s))))) k WHERE k IS NOT NULL), "
        "metric_id = COALESCE(metric_id, %s) WHERE id = %s RETURNING merged_into::text",
        (source_ids, finding, metric_id, rec_id),
    ).fetchone()
    if updated is None:
        return False
    if updated[0]:
        # A duplicate can match the old wording even after a merge.
        _link(conn, updated[0], None, source_ids, metric_id, finding)
        return False
    if insight_id is None:
        return False
    shown_sql, _ = card_shown_sql("r")
    holder = conn.execute(
        f"SELECT r.id::text, {shown_sql} FROM cmap.recommendation r "
        "WHERE r.insight_id = %s AND r.merged_into IS NULL",
        (insight_id,),
    ).fetchone()
    if holder is None:
        conn.execute(
            "UPDATE cmap.recommendation SET insight_id = %s "
            "WHERE id = %s AND insight_id IS NULL AND merged_into IS NULL",
            (insight_id, rec_id),
        )
        return False
    if holder[0] == rec_id or not holder[1]:
        return False
    merged = conn.execute(
        "UPDATE cmap.recommendation SET merged_into = %s, insight_id = %s "
        "WHERE id = %s AND status = 'proposed' AND insight_id IS NULL "
        "AND merged_into IS NULL RETURNING source_ids::text[]",
        (holder[0], insight_id, rec_id),
    ).fetchone()
    if merged is None:
        return False
    _link(conn, holder[0], None, merged[0], metric_id, finding)
    return True


def _store(
    conn: psycopg.Connection, community_id: str, rec: dict[str, Any], source_ids: list[str]
) -> str:
    if not source_ids:
        raise ValueError("a recommendation needs the sources it was written from")
    row = conn.execute(
        "INSERT INTO cmap.recommendation (community_id, problem, explanations, options, "
        "experiment, source_ids) VALUES (%s, %s, %s, %s, %s, %s::uuid[]) RETURNING id::text",
        (
            community_id,
            rec["problem"],
            json.dumps(rec["explanations"], ensure_ascii=False),
            json.dumps(rec["options"], ensure_ascii=False),
            json.dumps(rec["experiment"], ensure_ascii=False),
            source_ids,
        ),
    ).fetchone()
    return str(row[0])


def _already_decided(
    conn: psycopg.Connection, community_id: str, text: str
) -> bool:
    """Match a hidden decision by stored keys without reading its words."""
    if not text.strip():
        return False
    shown_sql, _ = card_shown_sql("r")
    row = conn.execute(
        "SELECT 1 FROM cmap.recommendation r WHERE r.community_id = %s "
        f"AND r.status <> 'proposed' AND NOT {shown_sql} "
        "AND cmap.passage_key(lower(btrim(%s))) = ANY(array_append(r.finding_keys, "
        "r.problem_key)) LIMIT 1",
        (community_id, text),
    ).fetchone()
    return row is not None


def _existing_block(problems: list[str]) -> str:
    """Numbered DATA list of problems already recommended (or ``none``)."""
    if not problems:
        return "none"
    return "\n".join(f"{index}. {text}" for index, text in enumerate(problems, 1))


def _duplicate_index(raw: Any, total: int) -> int | None:
    """The 1-based existing-problem number the model marked, if any is valid."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        index = raw
    elif isinstance(raw, float) and raw.is_integer():
        index = int(raw)
    elif isinstance(raw, str) and raw.strip().isdigit():
        index = int(raw.strip())
    else:
        return None
    return index if 1 <= index <= total else None


def run_recommend(settings: Settings | None = None) -> dict[str, Any]:
    """Write one deduplicated recommendation per qualifying finding."""
    cfg = settings if settings is not None else get_settings()
    frontier = _Frontier(cfg, "recommend")
    template = PROMPT_PATH.read_text(encoding="utf-8")
    stats: dict[str, Any] = {
        "candidates": 0,
        "recommendations": 0,
        "duplicates": 0,
        "merged": 0,
        "failed": 0,
        "capped": False,
    }
    # No connection is held across a model call: a run asks about 100+ findings
    # and the pool has few slots.
    pool = get_pool(cfg)
    with pool.connection() as conn:
        candidates = _candidates(conn)
        shown_sql, _ = card_shown_sql("r")
        stored = conn.execute(
            "SELECT r.id::text, r.problem FROM cmap.recommendation r "
            f"WHERE {shown_sql} ORDER BY r.created_at, r.id"
        ).fetchall()
        metrics = load_metrics(conn)
    existing_ids = [row[0] for row in stored]
    existing_problems = [str(row[1]) for row in stored]
    stats["candidates"] = len(candidates)
    existing_vectors = embed_texts(existing_problems, cfg) if existing_problems else []
    for candidate in candidates:
        finding = str(candidate["finding"].get("text") or "")
        with pool.connection() as conn:
            titles = _titles(conn, candidate["source_ids"])
            if len(titles) != len(candidate["source_ids"]):
                continue
            if _already_decided(conn, candidate["community_id"], finding):
                stats["duplicates"] += 1
                continue
            quotes = _quotes(conn, candidate)
            insights = _insights(conn, candidate["source_ids"])
        evidence = [finding]
        evidence.extend(item["quote"] for item in quotes)
        try:
            prompt = (
                template.replace("{{framing}}", framing_block(finding))
                .replace("{{context}}", _context(candidate, quotes, titles, frontier))
                .replace("{{existing_problems}}", _existing_block(existing_problems))
                .replace("{{metrics}}", _existing_block(_metric_lines(metrics)))
                .replace("{{insights}}", _existing_block([i["title"] for i in insights]))
            )
            result = frontier.ask(prompt)
        except FrontierCapReached:
            stats["capped"] = True
            break
        except Exception as exc:
            logger.warning("recommendation failed: %s", exc)
            stats["failed"] += 1
            continue
        picked = _duplicate_index(result.get("insight"), len(insights))
        insight_id = insights[picked - 1]["id"] if picked else None
        numbered = _duplicate_index(result.get("metric"), len(metrics))
        metric_id = metrics[numbered - 1]["id"] if numbered else None
        known = _duplicate_index(result.get("duplicate_of"), len(existing_problems))
        if known:
            stats["duplicates"] += 1
            with pool.connection() as conn:
                stats["merged"] += _link(
                    conn,
                    existing_ids[known - 1],
                    insight_id,
                    candidate["source_ids"],
                    metric_id,
                    finding,
                )
                conn.commit()
            continue
        rec = _normalise(result, set(titles), evidence)
        if rec is None:
            stats["failed"] += 1
            continue
        try:
            vector = embed_texts([rec["problem"]], cfg)[0]
        except Exception as exc:
            # Unchecked, it could repeat a stored or rejected card: skip this
            # one and keep the rest of the run.
            logger.warning("recommendation duplicate check failed: %s", exc)
            stats["failed"] += 1
            continue
        same = next(
            (
                n
                for n, other in enumerate(existing_vectors)
                if _cosine(vector, other) >= DEDUPE_COSINE
            ),
            None,
        )
        with pool.connection() as conn:
            # Legacy cards have no finding key. The generated problem may still match.
            if same is None and _already_decided(conn, candidate["community_id"], rec["problem"]):
                stats["duplicates"] += 1
                continue
            rec_id = (
                _store(conn, candidate["community_id"], rec, candidate["source_ids"])
                if same is None
                else existing_ids[same]
            )
            stats["merged"] += _link(
                conn, rec_id, insight_id, candidate["source_ids"], metric_id, finding
            )
            conn.commit()
        if same is not None:
            stats["duplicates"] += 1
            continue
        existing_ids.append(rec_id)
        existing_problems.append(rec["problem"])
        existing_vectors.append(vector)
        stats["recommendations"] += 1
    stats.update(frontier.usage)
    return stats


def _collapse_queued_duplicates(job: dict[str, Any]) -> int:
    """Drop redundant queued empty-payload ``recommend`` jobs before running."""
    if job.get("payload") or {}:
        return 0
    job_id = job.get("id")
    with get_pool().connection() as conn:
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('cmap.enqueue_recommend'))"
        )
        if job_id is None:
            cur = conn.execute(
                "DELETE FROM cmap.job "
                "WHERE kind = 'recommend' AND state = 'queued' "
                "AND payload = '{}'::jsonb"
            )
        else:
            cur = conn.execute(
                "DELETE FROM cmap.job "
                "WHERE kind = 'recommend' AND state = 'queued' "
                "AND payload = '{}'::jsonb AND id <> %s::uuid",
                (job_id,),
            )
        conn.commit()
        return int(cur.rowcount or 0)


def handle_recommend(job: dict[str, Any]) -> None:
    """Job ``recommend``: recommendations for the current map's problems."""
    collapsed = _collapse_queued_duplicates(job)
    if collapsed:
        logger.info("collapsed %d duplicate queued recommend job(s)", collapsed)
    stats = run_recommend()
    job_id = job.get("id")
    if job_id is not None:
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = jsonb_set(payload, '{usage}', %s::jsonb) "
                "WHERE id = %s",
                (json.dumps(stats), job_id),
            )
            conn.commit()
    logger.info("recommend stats=%s", stats)
