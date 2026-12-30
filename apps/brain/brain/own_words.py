"""Nothing Oracle writes repeats a withheld source word for word (#2053, #2343).

``mail_privacy`` decides which sources are withheld and hides their quotes,
titles and files. This module finds their words inside Oracle's own prose:
answers check every sentence with it, and report builds check every text they
store or reuse, rewording only the ones that copy.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from pathlib import Path
from typing import Any

from brain.config import Settings
from brain.lang import is_cjk
from brain.llm import parse_json_reply
from brain.mail_privacy import withheld_ids
from brain.stage_chat import stage_chat
from brain.text_util import sentence_slices, simplified_fold

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
REWORD_PROMPT_PATH = PROMPTS_DIR / "own_words.md"
CHECK_PROMPT_PATH = PROMPTS_DIR / "support_check.md"

# This many ordinary words in a row shared with a withheld source is a copy.
COPIED_WORDS = 6
WORKERS = 8
_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")
# Chinese characters, but not the size in "4万" (40,000).
_CJK_BESIDE = re.compile(r"(?<![0-9十百千万亿萬億])[十百千万亿萬億]|(?![十百千万亿萬億])[\u4e00-\u9fff]")
_FOLD_BREAK = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")


# Folded texts, never joined: many reports share one large source.
Texts = tuple[str, ...]


class OwnWordsError(RuntimeError):
    """The rewording model could not be used."""


def _words(text: str) -> list[str]:
    """Whitespace words, with every CJK character a word of its own."""
    return _CJK_CHAR.sub(r" \g<0> ", text).split()


def folded(text: str) -> str:
    """``fold_key`` split into words, fast enough for a 9 MB spreadsheet."""
    plain = simplified_fold(text.casefold().replace("'", "").replace("’", ""))
    spaced = _CJK_CHAR.sub(r" \g<0> ", plain)
    return f" {_FOLD_BREAK.sub(' ', spaced).strip()} "


def _ordinary(word: str) -> float:
    """What a word adds to a copied run: names, numbers and codes add nothing."""
    if is_cjk(word[0]):
        return 0.5
    letters = [ch for ch in word if ch.isalnum()]
    if not letters or any(ch.isdigit() for ch in letters):
        return 0
    return letters[0].islower() or (len(letters) > 1 and word.isupper())


def _runs(text: str) -> list[str]:
    """Every stretch of ``text`` just long enough to be a copy, folded."""
    words = [(folded(w).strip(), _ordinary(w)) for w in _words(text)]
    words = [item for item in words if item[0]]
    runs: list[str] = []
    for start in range(len(words)):
        total = 0.0
        for end in range(start, len(words)):
            total += words[end][1]
            if total >= COPIED_WORDS:
                runs.append(f" {' '.join(word for word, _ in words[start : end + 1])} ")
                break
    return runs


def copies(text: str, withheld: Texts, shown: Texts) -> bool:
    """Whether ``text`` repeats a long run of a withheld source word for word.

    ``withheld`` and ``shown`` are lists of folded texts, compared one by one;
    words an open source also says may be repeated.
    """
    return bool(withheld) and any(
        any(run in one for one in withheld) and not any(run in one for one in shown)
        for run in _runs(text)
    )


def _copying(texts: Sequence[tuple[str, Texts, Texts]]) -> list[int]:
    """The indexes of ``texts`` that ``copies``, reading each source only once.

    A run is at least COPIED_WORDS words long, so a source that does not hold
    its first words cannot hold the run.
    """
    runs = [_runs(text) if withheld else [] for text, withheld, _shown in texts]
    wanted = {tuple(run.split()[:COPIED_WORDS]) for found in runs for run in found}
    held: dict[str, set[tuple[str, ...]]] = {}
    for one in {one for _text, withheld, _shown in texts for one in withheld}:
        held[one] = set()
        for passage in one.split("|"):
            words = passage.split()
            held[one] |= wanted.intersection(
                zip(*(words[i:] for i in range(COPIED_WORDS)), strict=False)
            )
    return [
        i
        for i, (_text, withheld, shown) in enumerate(texts)
        if any(
            any(tuple(run.split()[:COPIED_WORDS]) in held[one] and run in one for one in withheld)
            and not any(run in one for one in shown)
            for run in runs[i]
        )
    ]


def codes(text: str) -> set[str]:
    """The numbers, dates and codes a text states, without Chinese words around them."""
    return {
        word.casefold()
        for word in re.findall(r"\w+(?:[-./,:]\w+)*", _CJK_BESIDE.sub(" ", text))
        if any(ch.isdigit() for ch in word)
    }


def withheld_texts(
    conn: Any, sources: set[str], passages: set[str]
) -> tuple[list[str], set[str]]:
    """Folded text of the withheld ones, and every withheld source's id.

    A withheld source in ``sources`` counts whole; ``passages`` count alone.
    """
    hidden, hidden_passages = withheld_ids(conn, sources, passages)
    if not hidden:
        return [], set()
    rows = conn.execute(
        "SELECT text FROM cmap.chunk WHERE source_id = ANY(%s::uuid[]) "
        "UNION SELECT text FROM cmap.chunk WHERE id = ANY(%s::uuid[])",
        (sorted(sources & hidden.keys()), sorted(hidden_passages)),
    ).fetchall()
    return [folded(str(row[0])) for row in rows], set(hidden)


def _ask(prompt: str, field: str, settings: Settings) -> str:
    """One field of a small JSON reply; empty when the model gives none."""
    try:
        body = stage_chat(
            "flat",
            [{"role": "user", "content": prompt}],
            settings,
            max_tokens=1500,
            response_format={"type": "json_object"},
            timeout=60.0,
            error_cls=OwnWordsError,
            label="own words",
        )
        value = parse_json_reply(str(body["choices"][0]["message"]["content"]))
        return str(value[field]).strip()
    except Exception as exc:  # noqa: BLE001 - a failed call must never lose the report
        logger.warning("own words: no usable reply (%s)", type(exc).__name__)
        return ""


def _reworded(
    text: str, withheld: Texts, shown: Texts, settings: Settings
) -> tuple[str, bool]:
    """``text`` in other words, else without the sentences that copy (True)."""
    prompt = REWORD_PROMPT_PATH.read_text(encoding="utf-8").replace("{{text}}", text)
    new = _ask(prompt, "text", settings)
    if new and not copies(new, withheld, shown) and codes(text) <= codes(new):
        check = CHECK_PROMPT_PATH.read_text(encoding="utf-8")
        check = check.replace("{{sentence}}", new).replace("{{evidence}}", text)
        if _ask(check, "support", settings).casefold() == "supported":
            return new, False
    kept = "".join(
        sentence + separator
        for sentence, separator in sentence_slices(text)
        if not copies(sentence, withheld, shown)
    ).strip()
    return ("" if copies(kept, withheld, shown) else kept), True


def reword(
    texts: Sequence[tuple[str, Texts, Texts]], settings: Settings
) -> dict[int, tuple[str, bool]]:
    """``{index: (new text, cut)}`` for each ``(text, withheld, shown)`` that copies.

    ``cut`` says the model gave nothing usable, so the copying sentences were
    left out; the text is empty when nothing could be kept. No model is asked
    about a text that does not copy.
    """
    found = _copying(texts)
    if not found:
        return {}
    with ThreadPoolExecutor(max_workers=min(WORKERS, len(found))) as pool:
        futures = {
            i: pool.submit(copy_context().run, partial(_reworded, *texts[i], settings))
            for i in found
        }
        return {i: future.result() for i, future in futures.items()}


class SourceTexts:
    """Folded texts of the sources reports cite, each read once per build."""

    def __init__(self) -> None:
        self._withheld: dict[str, str] = {}
        self._shown: dict[str, str] = {}

    def load(self, conn: Any, source_ids: Iterable[str]) -> None:
        new = {str(s) for s in source_ids} - self._withheld.keys() - self._shown.keys()
        if not new:
            return
        hidden, _ = withheld_ids(conn, new, set())
        found: dict[str, list[str]] = {source_id: [] for source_id in new}
        for source_id, text in conn.execute(
            "SELECT source_id::text, text FROM cmap.chunk "
            "WHERE source_id = ANY(%s::uuid[])",
            (sorted(new),),
        ).fetchall():
            found[source_id].append(folded(str(text)))
        for source_id, parts in found.items():
            side = self._withheld if source_id in hidden else self._shown
            # "|" keeps a run from spanning two passages.
            side[source_id] = "|".join(parts)

    def of(self, source_ids: Iterable[str]) -> tuple[Texts, Texts]:
        """The withheld and the open texts behind one report."""
        ids = sorted({str(s) for s in source_ids})
        return (
            tuple(self._withheld[s] for s in ids if s in self._withheld),
            tuple(self._shown[s] for s in ids if s in self._shown),
        )
