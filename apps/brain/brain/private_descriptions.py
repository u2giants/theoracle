"""Count private content in Map descriptions made from email or Teams (#520, Q115).

Job ``count_private_descriptions``. Nothing queues it by itself and it changes no
description. It walks the items in id order in short runs; a run that is out of
time queues the next one. The report stays on the finished job: counts, and the
ids and kinds of the marked items. It never holds a name or text.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from psycopg.types.json import Json

from brain import ai_cost
from brain.config import Settings, get_settings
from brain.db import LIVE_SOURCE_SQL, get_pool, insert_job
from brain.llm import is_billing_refusal, message_content, parse_json_reply, reply_observer
from brain.seats import stage_model
from brain.stage_chat import stage_chat

logger = logging.getLogger(__name__)

KIND = "count_private_descriptions"
KINDS = frozenset(
    "health family pay tax retirement bank job performance legal password tax_unnamed".split()
)
FIRST = "00000000-0000-0000-0000-000000000000"
PAGE = 1000  # items read at a time
GROUP_CHARS = 5000  # text per question
THREADS = 8
RUN_SECONDS = 600.0
MAX_USD = 6.0
MAX_FAILED_SHARE = 0.1
PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "private_lines.md"

_ITEMS_SQL = (
    "SELECT e.id::text, e.canonical_name, e.description FROM cmap.entity e "
    "WHERE e.id > %s::uuid AND e.description <> '' AND EXISTS ("
    "SELECT 1 FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
    "JOIN cmap.source s ON s.id = c.source_id "
    f"WHERE m.entity_id = e.id AND {LIVE_SOURCE_SQL} AND s.origin IN ('email', 'teams_chat')) "
    "ORDER BY e.id LIMIT %s"
)

Item = tuple[str, str]


class PrivateCountError(RuntimeError):
    """A group of descriptions could not be judged."""


class PrivateCountRefusedError(PrivateCountError):
    """The provider refused over billing; ``state`` is where the next try goes on."""

    def __init__(self, state: dict[str, Any], cause: Exception) -> None:
        super().__init__(str(cause))
        self.state = state


def _marks(reply: str) -> list[tuple[int, str]]:
    """Line and kind of each mark; anything but the wanted JSON is an error."""
    try:
        return [
            (int(mark["line"]), str(mark.get("kind") or "other"))
            for mark in parse_json_reply(reply)["private"]
        ]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PrivateCountError("the private-content check gave no usable reply") from exc


def _groups(items: list[Item]) -> list[list[Item]]:
    """Items packed into questions of about ``GROUP_CHARS`` characters."""
    groups: list[list[Item]] = []
    size = 0
    for item in items:
        if not groups or size + len(item[1]) > GROUP_CHARS:
            groups.append([])
            size = 0
        groups[-1].append(item)
        size += len(item[1])
    return groups


def judge(
    cfg: Settings, group: list[Item], *, charges: list[float | None] | None = None
) -> tuple[dict[str, str], float]:
    """Keep charges even when parsing fails or the provider refuses a retry."""
    costs: list[float | None] = [] if charges is None else charges

    def charge(body: dict[str, Any], model: str) -> None:
        try:
            costs.append(ai_cost.reply_cost(body, model))
        except Exception:
            costs.append(None)

    lines = "\n".join(f"[{n}] {text}" for n, (_, text) in enumerate(group))
    prompt = PROMPT_PATH.read_text(encoding="utf-8").replace("{{lines}}", lines)
    token = reply_observer.set(charge)
    try:
        body = stage_chat(
            "flat",
            [{"role": "user", "content": prompt}],
            cfg,
            max_tokens=8000,
            reasoning={"effort": "low"},
            response_format={"type": "json_object"},
            timeout=120.0,
            error_cls=PrivateCountError,
            label="private descriptions",
            parse=_marks,
            # The backup model misses more private content.
            _allow_model_fallback=False,
        )
    finally:
        reply_observer.reset(token)
    if not costs:
        charge(body, stage_model(cfg, "flat") or "")
    if None in costs:
        raise PrivateCountError("the private-content check has no known price")
    found = {
        group[line][0]: kind if kind in KINDS else "other"
        for line, kind in _marks(message_content(body))
        if 0 <= line < len(group)
    }
    return found, sum(cost for cost in costs if cost is not None)


def count_private(cfg: Settings, state: dict[str, Any]) -> dict[str, Any]:
    """Judge the items after ``state["after"]`` until time, money or items run out."""
    started = time.monotonic()
    report: dict[str, Any] = {
        "after": state.get("after") or FIRST,
        "judged": state.get("judged") or 0,
        "failed": state.get("failed") or 0,
        "usd": state.get("usd") or 0.0,
        "max_usd": state.get("max_usd", MAX_USD),
        "marked": dict(state.get("marked") or {}),
    }

    def one(group: list[Item]) -> tuple[dict[str, str] | Exception, list[float | None]]:
        charges: list[float | None] = []
        try:
            found, _ = judge(cfg, group, charges=charges)
            return found, charges
        except Exception as exc:
            return exc, charges

    if report["usd"] >= report["max_usd"]:
        return {**report, "stopped": "money"}
    with ThreadPoolExecutor(THREADS) as threads:
        while True:
            with get_pool(cfg).connection() as conn:
                rows = conn.execute(_ITEMS_SQL, (report["after"], PAGE)).fetchall()
            if not rows:
                return {**report, "stopped": "done"}
            items = [(row[0], " ".join(f"{row[1]}: {row[2]}".split())) for row in rows]
            groups = _groups(items)
            for start in range(0, len(groups), THREADS):
                if time.monotonic() - started >= RUN_SECONDS:
                    return {**report, "stopped": "time"}
                batch = groups[start : start + THREADS]
                results = list(threads.map(one, batch))
                # Account for every sibling before deciding whether to replay this batch.
                report["usd"] += sum(
                    cost for _, costs in results for cost in costs if cost is not None
                )
                refusal = None
                unknown = False
                for result, costs in results:
                    if isinstance(result, Exception) and is_billing_refusal(result):
                        refusal = result
                    elif not costs:
                        unknown = True
                    if None in costs:
                        unknown = True
                if unknown:
                    return {**report, "stopped": "unknown_price"}
                if refusal is not None:
                    raise PrivateCountRefusedError(report, refusal) from refusal
                for group, (result, _) in zip(batch, results, strict=True):
                    if isinstance(result, Exception):
                        logger.warning(
                            "%s: %d items not judged: %s", KIND, len(group), type(result).__name__
                        )
                        report["failed"] += len(group)
                    else:
                        report["judged"] += len(group)
                        report["marked"].update(result)
                report["after"] = batch[-1][-1][0]
                if report["usd"] >= report["max_usd"]:
                    return {**report, "stopped": "money"}
                if report["failed"] > MAX_FAILED_SHARE * (report["judged"] + report["failed"]):
                    return {**report, "stopped": "failures"}


def handle_count_private_descriptions(job: dict[str, Any]) -> None:
    """One run. Start it with ``{}``, or ``{"max_usd": 3}`` for another limit."""
    cfg = get_settings()
    if not stage_model(cfg, "flat"):
        raise PrivateCountError("no model is set for stage flat")
    try:
        report = count_private(cfg, job.get("payload") or {})
    except PrivateCountRefusedError as exc:
        with get_pool(cfg).connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = payload || %s::jsonb WHERE id = %s",
                (Json(exc.state), job["id"]),
            )
            conn.commit()
        raise
    report["kinds"] = dict(Counter(report["marked"].values()))
    with get_pool(cfg).connection() as conn:
        if report["stopped"] == "time":
            insert_job(
                conn, KIND, {k: v for k, v in report.items() if k not in ("stopped", "kinds")}
            )
        conn.execute(
            "UPDATE cmap.job SET payload = payload || %s::jsonb WHERE id = %s",
            (Json({"report": report}), job["id"]),
        )
        conn.commit()
    logger.info("%s: %s", KIND, {k: v for k, v in report.items() if k != "marked"})
