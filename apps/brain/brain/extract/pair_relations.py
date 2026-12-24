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
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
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
TYPES = "relations_types.txt"

Pair = tuple[str, str]


@lru_cache
def _prompt(name: str) -> str:
    return (_PROMPTS / name).read_text(encoding="utf-8")


def _fill(name: str, **values: str) -> str:
    """Fill every placeholder in one pass, so text holding ``{{x}}`` stays text."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], _prompt(f"{name}.md"))


def prompt_hash() -> str:
    combined = "\n---\n".join(
        _prompt(name)
        for name in (TYPES, "relations_reread.md", "relations_label.md")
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
                # Company documents: only hosts that do not keep or train on the text.
                "provider": {"data_collection": "deny"},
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


def _answered(row: Any) -> bool:
    """A usable answer names a type and, for a relation, its direction."""
    if not isinstance(row, dict) or not str(row.get("type") or "").strip():
        return False
    row["type"] = str(row["type"]).strip().upper()
    row["dir"] = str(row.get("dir") or "").strip().upper()
    return row["type"] == "NONE" or row["dir"] in {"AB", "BA"}


def _parse_labels(content: str, *, count: int) -> dict[str, Any]:
    # strict=False: quotes copied from spreadsheets carry raw tabs.
    reply = json.loads(content[content.find("{") : content.rfind("}") + 1], strict=False)
    if not isinstance(reply, dict):
        raise ValueError("labels are not an object")
    missing = [n for n in range(1, count + 1) if not _answered(reply.get(str(n)))]
    if missing:
        raise ValueError(f"{len(missing)} of {count} pairs have no answer")
    return reply


def _choose_pairs(
    known: list[str],
    found: set[Pair],
    anchor: str,
    sentences: list[str],
    in_text: dict[str, str],
) -> tuple[list[Pair], int]:
    """Pairs to label (normalized, sorted names), and how many the cap left out.

    A name only a reread found is paired only where that reread linked it.
    """
    anchor = _norm(anchor)
    pairs = [
        pair
        for pair in sorted(found.union(itertools.combinations(sorted(known), 2)))
        if in_text[pair[0]] in anchor or in_text[pair[1]] in anchor
    ]
    if len(pairs) <= MAX_PAIRS:
        return pairs, 0
    folded = [_norm(sentence) for sentence in sentences]
    where = {
        name: [n for n, text in enumerate(folded) if in_text[name] in text]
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
        # Normalized label -> the label shown, how the text spells it, its prompt
        # key, a new name's type. A name used for two types is labeled "Design (Process)".
        self.names: dict[str, str] = {}
        self.in_text: dict[str, str] = {}
        self.keys: dict[str, str] = {}
        self.kinds: dict[str, str] = {}
        shared = Counter(_norm(item.name) for item in self.known.values())
        for item in self.known.values():
            name = _norm(item.name)
            label = f"{item.name} ({item.entity_type})" if shared[name] > 1 else item.name
            self.names.setdefault(_norm(label), label)
            self.in_text.setdefault(_norm(label), name)
            self.keys.setdefault(_norm(label), item.key)

    def reread_prompt(self) -> str:
        return _fill(
            "relations_reread",
            types=_prompt(TYPES).strip(),
            names="; ".join(self.names.values()),
            sentences="\n".join(f"[{n}] {s}" for n, s in enumerate(self.sentences, 1)),
        )

    def label_prompt(self, batch: list[Pair]) -> str:
        return _fill(
            "relations_label",
            types=_prompt(TYPES).strip(),
            text=self.text,
            pairs="\n".join(
                f'{n}. A = "{self.names[a]}" | B = "{self.names[b]}"'
                for n, (a, b) in enumerate(batch, 1)
            ),
        )

    def add_reread(self, reply: dict[str, Any]) -> set[Pair]:
        """Take a reread's new names, and return the pairs it linked."""
        kinds = {
            _norm(str(row.get("name") or "")): str(row.get("kind") or "")
            for row in reply.get("new_names") or []
            if isinstance(row, dict)
        }
        found: set[Pair] = set()
        for row in reply.get("relations") or []:
            if not isinstance(row, dict):
                continue
            ends = [str(row.get(side) or "").strip() for side in ("from", "to")]
            for name in ends:
                folded = _norm(name)
                if (
                    folded not in self.names
                    and folded not in self.in_text.values()
                    and 2 < len(folded) < 90
                    and folded in self.folded
                    and kinds.get(folded) in ENTITY_TYPES
                ):
                    self.names[folded] = name
                    self.in_text[folded] = folded
                    self.kinds[folded] = kinds[folded]
            a, b = sorted(_norm(name) for name in ends)
            if a != b and a in self.names and b in self.names:
                found.add((a, b))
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
                        "type": self.kinds[name],
                        "name": self.names[name],
                        "quote": next(
                            (s for s in self.sentences if name in _norm(s)),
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
                    copy_context().run,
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

        pairs, skipped = _choose_pairs(
            known, found, view.anchor, view.sentences, view.in_text
        )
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
            rel_type = row["type"]
            if rel_type == "NONE":
                continue
            if rel_type not in rel.REL_TYPES:
                counters.drop("unknown_type")
                continue
            if rel.find_quote(view.pairs, str(row.get("quote") or "")) is None:
                counters.drop("quote_mismatch")
                continue
            labels.setdefault(pair, {})[stage] = {
                **row,
                "type": rel_type,
                "ends": pair[::-1] if row["dir"] == "BA" else pair,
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
