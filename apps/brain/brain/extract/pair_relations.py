"""Find-then-label relations for uploaded documents (bake-off 2026-12-22).

One call per passage stops early: it missed about 70% of the stated relations.
Here two cheap models first reread the passage sentence by sentence to name
things the flat stage missed. Then each model labels every pair of names on
its own, never seeing another model's answer. A pair is kept when either model
finds a relation; when they differ, the ``relations`` seat's label wins.

Every pair needs a name from the anchor passage: pairs that sit wholly in the
context passage were labeled when that passage was the anchor. The method runs
only when both the ``relations`` and ``relations_second`` seats are filled.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import random
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache, partial
from pathlib import Path
from typing import Any

import httpx

from brain.config import Settings
from brain.extract import relations as rel
from brain.extract.flat import ENTITY_TYPES
from brain.llm import (
    is_non_retryable_exception,
    message_content,
    post_chat_with_rescue,
)
from brain.seats import stage_model

logger = logging.getLogger(__name__)

STAGES = ("relations", "relations_second")
PAIRS_PER_CALL = 15
# Dense tables can name 100 things (thousands of pairs). Past this, the pairs
# whose names sit closest together in the text are labeled.
MAX_PAIRS = 900
CALLS_PER_WINDOW = 10
# Share of kept relations both judges approved, by how the two models agreed.
CONFIDENCE_SAME = 0.9
CONFIDENCE_FIRST = 0.7
CONFIDENCE_SECOND_ONLY = 0.6

_PROMPTS = Path(__file__).resolve().parents[1] / "prompts"

Name = tuple[str, str]  # normalized surface, entity type
Pair = tuple[Name, Name]


@lru_cache
def _prompt(name: str) -> str:
    return (_PROMPTS / f"{name}.md").read_text(encoding="utf-8")


def _fill(name: str, **values: str) -> str:
    """Fill every placeholder in one pass, so text holding ``{{x}}`` stays text."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], _prompt(name))


def prompt_hash() -> str:
    combined = "\n---\n".join(
        _prompt(name)
        for name in ("relations_types", "relations_reread", "relations_label")
    )
    return hashlib.sha256(f"relations_pairs:{combined}".encode()).hexdigest()


def enabled(settings: Settings) -> bool:
    return all(stage_model(settings, stage) for stage in STAGES)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().casefold())


def _sentences(texts: list[str]) -> list[str]:
    out: dict[str, None] = {}
    for text in texts:
        for part in re.split(r"(?<=[.!?。！？])\s+|\n+", text):
            if len(part.strip()) > 3:
                out.setdefault(part.strip())
    return list(out)


def _ask(
    prompt: str,
    counters: rel._Counters,
    *,
    stage: str,
    parse: Callable[[str], Any],
) -> Any:
    """One JSON call to ``stage``'s model; a cut-off reply is asked again with more room."""
    for max_tokens in (rel.MAX_TOKENS, rel.TRUNCATION_RETRY_MAX_TOKENS):
        counters.take_frontier_call()
        body = post_chat_with_rescue(
            {
                "model": stage_model(counters.settings, stage),
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
                "max_tokens": max_tokens,
                "response_format": {"type": "json_object"},
                # Default reasoning can use the whole budget and return nothing.
                "reasoning": {"effort": "low"},
            },
            settings=counters.settings,
            timeout=180.0,
            error_cls=rel.RelationsError,
            label="relations pairs",
            stage=stage,
        )
        rel._bump_usage(body, counters)
        if rel._finish_reason(body) != "length":
            break
    try:
        return parse(message_content(body))
    except (ValueError, TypeError, KeyError) as exc:
        raise rel.RelationsError(f"relations pairs reply not usable: {exc}") from exc


def _parse_labels(content: str, *, count: int) -> dict[str, Any]:
    # strict=False: quotes copied from spreadsheets carry raw tabs.
    reply = json.loads(content[content.find("{") : content.rfind("}") + 1], strict=False)
    if not isinstance(reply, dict):
        raise ValueError("labels are not an object")
    missing = [n for n in range(1, count + 1) if not isinstance(reply.get(str(n)), dict)]
    if missing:
        raise ValueError(f"{len(missing)} of {count} pairs have no answer")
    for n in range(1, count + 1):
        row = reply[str(n)]
        kind = row.get("type")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError(f"pair {n} has no type")
        direction = str(row.get("dir")).strip().upper()
        if kind.strip().upper() != "NONE" and direction not in ("AB", "BA"):
            raise ValueError(f"pair {n} has no valid direction")
    return reply


def _choose_pairs(
    known: list[Name], found: set[Pair], anchor: str, sentences: list[str]
) -> tuple[list[Pair], int]:
    """Pairs to label (normalized, sorted names), and how many the cap left out.

    A name only a reread found is paired only where that reread linked it.
    """
    anchor = _norm(anchor)
    pairs = [
        pair
        for pair in sorted(found.union(itertools.combinations(sorted(known), 2)))
        if pair[0][0] in anchor or pair[1][0] in anchor
    ]
    if len(pairs) <= MAX_PAIRS:
        return pairs, 0
    folded = [_norm(sentence) for sentence in sentences]
    where = {
        name: [n for n, text in enumerate(folded) if name[0] in text]
        for name in set(itertools.chain.from_iterable(pairs))
    }

    def nearest_first(pair: Pair) -> tuple[bool, int, Pair]:
        gaps = (abs(x - y) for x in where[pair[0]] for y in where[pair[1]])
        return pair not in found, min(gaps, default=len(folded)), pair

    return sorted(pairs, key=nearest_first)[:MAX_PAIRS], len(pairs) - MAX_PAIRS


class _Window:
    """The names, sentences and text of one window."""

    def __init__(self, window: list[rel.WindowEntry]) -> None:
        self.known = {item.key: item for item in rel.known_mentions(window)}
        self.pairs = [(cid, text) for cid, text, _mentions in window]
        texts = [text for _cid, text in self.pairs]
        self.anchor = texts[-1]
        self.text = "\n\n".join(texts)
        self.folded = _norm(self.text)
        self.sentences = _sentences(texts)
        self.names: dict[Name, str] = {}
        self.keys: dict[Name, str] = {}
        self.by_surface: dict[str, set[Name]] = {}
        for item in self.known.values():
            name = (_norm(item.name), item.entity_type)
            self.names.setdefault(name, item.name)
            self.keys.setdefault(name, item.key)
            self.by_surface.setdefault(name[0], set()).add(name)

    def _display(self, name: Name) -> str:
        surface, kind = name
        if len(self.by_surface[surface]) > 1:
            return f"{self.names[name]} ({kind})"
        return self.names[name]

    def reread_prompt(self) -> str:
        return _fill(
            "relations_reread",
            types=_prompt("relations_types").strip(),
            names="; ".join(self.names.values()),
            sentences="\n".join(f"[{n}] {s}" for n, s in enumerate(self.sentences, 1)),
        )

    def label_prompt(self, batch: list[Pair]) -> str:
        return _fill(
            "relations_label",
            types=_prompt("relations_types").strip(),
            text=self.text,
            pairs="\n".join(
                f'{n}. A = "{self._display(a)}" | B = "{self._display(b)}"'
                for n, (a, b) in enumerate(batch, 1)
            ),
        )

    def add_reread(self, reply: dict[str, Any]) -> set[Pair]:
        """Take a reread's new names, and return the pairs it linked."""
        kinds: dict[str, set[str]] = {}
        for row in reply.get("new_names") or []:
            if isinstance(row, dict):
                kind = str(row.get("kind") or "")
                if kind in ENTITY_TYPES:
                    kinds.setdefault(_norm(str(row.get("name") or "")), set()).add(kind)
        found: set[Pair] = set()
        for row in reply.get("relations") or []:
            if not isinstance(row, dict):
                continue
            ends = [str(row.get(side) or "").strip() for side in ("from", "to")]
            for name in ends:
                folded = _norm(name)
                if not 2 < len(folded) < 90 or folded not in self.folded:
                    continue
                for kind in kinds.get(folded, ()):
                    identity = (folded, kind)
                    self.names.setdefault(identity, name)
                    self.by_surface.setdefault(folded, set()).add(identity)
            # Rereads give only surfaces. Let the labelers judge each possible type.
            left, right = (self.by_surface.get(_norm(name), set()) for name in ends)
            for a, b in itertools.product(left, right):
                if a != b:
                    found.add((min(a, b), max(a, b)))
        return found

    def payload(self, labels: dict[Pair, dict[str, dict[str, Any]]]) -> dict[str, Any]:
        """The chosen labels in the relations prompt's reply format."""
        relations: list[dict[str, Any]] = []
        new_mentions: list[dict[str, Any]] = []
        for pair, by_stage in labels.items():
            best = by_stage.get(STAGES[0]) or by_stage[STAGES[1]]
            answers = {(row["type"], row["ends"]) for row in by_stage.values()}
            if len(by_stage) == 2 and len(answers) == 1:
                confidence = CONFIDENCE_SAME
            elif STAGES[0] in by_stage:
                confidence = CONFIDENCE_FIRST
            else:
                confidence = CONFIDENCE_SECOND_ONLY
            for name in pair:
                if name in self.keys:
                    continue
                self.keys[name] = f"x{len(new_mentions) + 1}"
                new_mentions.append(
                    {
                        "key": self.keys[name],
                        "type": name[1],
                        "name": self.names[name],
                        "quote": next(
                            (s for s in self.sentences if name[0] in _norm(s)),
                            self.names[name],
                        ),
                    }
                )
            source, target = best["ends"]
            stance = str(best.get("stance") or "").strip().lower()
            quote = str(best["quote"])
            relations.append(
                {
                    "from": self.keys[source],
                    "to": self.keys[target],
                    "type": best["type"],
                    "description": str(best.get("description") or "").strip() or quote,
                    "stance": stance if stance in rel.STANCES else "report",
                    "confidence": confidence,
                    "quote": quote,
                }
            )
        return {"relations": relations, "new_mentions": new_mentions}


def extract_window(
    chunk_id: str, window: list[rel.WindowEntry], counters: rel._Counters
) -> rel.ChunkResult:
    """Reread, label every pair, and return the window's validated relations."""
    view = _Window(window)
    with ThreadPoolExecutor(
        max_workers=CALLS_PER_WINDOW, thread_name_prefix="relations-pairs"
    ) as pool:

        def ask_all(jobs: list[tuple[str, str, Callable[[str], Any]]]) -> list[Any]:
            futures = [
                pool.submit(
                    rel._call_with_retries,
                    prompt,
                    chunk_id,
                    counters,
                    partial(_ask, stage=stage, parse=parse),
                )
                for stage, prompt, parse in jobs
            ]
            replies: list[Any] = []
            try:
                for future in futures:
                    try:
                        replies.append(future.result())
                    except rel.FrontierCapReached:
                        raise
                    except (rel.RelationsError, httpx.HTTPError) as exc:
                        if is_non_retryable_exception(exc) or rel._is_billing_error(exc):
                            raise
                        # One reply is unusable: the other model may still cover it.
                        replies.append(exc)
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
            return replies

        prompt = view.reread_prompt()
        known = list(view.keys)
        found: set[Pair] = set()
        rereads = ask_all([(s, prompt, rel.parse_relations_json) for s in STAGES])
        if errors := [reply for reply in rereads if isinstance(reply, Exception)]:
            if len(errors) == len(rereads):
                raise errors[0]
            counters.bump("rereads_failed", len(errors))
        for reply in rereads:
            if not isinstance(reply, Exception):
                found |= view.add_reread(reply)

        pairs, skipped = _choose_pairs(known, found, view.anchor, view.sentences)
        counters.bump("pairs_labeled", len(pairs))
        if skipped:
            counters.bump("pairs_skipped", skipped)
            logger.info(
                "relations chunk %s: %d far-apart pairs not labeled", chunk_id, skipped
            )

        batches: list[tuple[str, list[Pair]]] = []
        for stage in STAGES:
            order = list(pairs)
            random.Random(f"{stage}{chunk_id}").shuffle(order)
            batches += [
                (stage, order[at : at + PAIRS_PER_CALL])
                for at in range(0, len(order), PAIRS_PER_CALL)
            ]
        replies = ask_all(
            [
                (stage, view.label_prompt(batch), partial(_parse_labels, count=len(batch)))
                for stage, batch in batches
            ]
        )

    labels: dict[Pair, dict[str, dict[str, Any]]] = {}
    failed: dict[str, set[Pair]] = {stage: set() for stage in STAGES}
    for (stage, batch), reply in zip(batches, replies, strict=True):
        if isinstance(reply, Exception):
            failed[stage].update(batch)
            if failed[STAGES[0]] & failed[STAGES[1]]:
                raise reply  # neither model answered for some pair: retry the passage
            continue
        for n, pair in enumerate(batch, 1):
            row = reply[str(n)]
            rel_type = row["type"].strip().upper()
            if rel_type == "NONE":
                continue
            if rel_type not in rel.REL_TYPES:
                counters.drop("unknown_type")
                continue
            if rel.find_quote(view.pairs, str(row.get("quote") or "")) is None:
                counters.drop("quote_mismatch")
                continue
            reverse = row["dir"].strip().upper() == "BA"
            labels.setdefault(pair, {})[stage] = {
                **row,
                "type": rel_type,
                "ends": pair[::-1] if reverse else pair,
            }

    one_answer = sum(len(missed) for missed in failed.values())
    if one_answer:
        counters.bump("pairs_one_answer", one_answer)
    payload = {
        "method": "pairs",
        "pairs_one_answer": one_answer,
        "pairs": len(pairs),
        "pairs_skipped": skipped,
        **view.payload(labels),
    }
    relations, new_mentions, drops = rel.validate_response(view.pairs, view.known, payload)
    for reason, amount in drops.items():
        counters.drop(reason, amount)
    return rel.ChunkResult(
        chunk_id=chunk_id,
        known=view.known,
        payload=payload,
        relations=relations,
        new_mentions=new_mentions,
        covered_chunk_ids=(chunk_id,),
    )
