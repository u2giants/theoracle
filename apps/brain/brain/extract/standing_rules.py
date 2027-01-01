"""A notice sent again and again is one standing rule, not a decision a copy (#768).

On 2026-12-31 half of the 45,582 stored decisions were copies of one sample
notice. An AI chat approves the wordings of a rule by hand; nothing here makes
one by itself, because a wrong notice would hide real decisions.

Then a quote that is an unbroken part of an approved wording is a repeat: one
row in ``cmap.decision_repeat`` and no decision. One other word, another kind,
or a word of change beside it, and it stays a decision. The rule is shown as one
``cmap.decision_record`` of kind ``rule``, quoted from a message everybody may
open; dates and counts are read over the messages the reader may open.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from brain.config import Settings
from brain.embed import EmbedError, embed_texts, vector_literal
from brain.extract.decision_check import _folded, _locate, speaker_of
from brain.visibility import source_visible_sql

logger = logging.getLogger(__name__)

# Measured 2026-12-31: notices had 12 to 111 speakers, quoted decisions up to 10.
MIN_CONVERSATIONS = 20
MIN_SPEAKERS = 12
MIN_WORDS = 5
MIN_CJK = 10
NEAR = 0.8
PAGE = 500
NEARBY = 80
SUMMARY = "Standing rule: the same notice is sent with many messages."

# Beside a notice these may change it. In 22,445 copies one had such a word.
_CHANGES = re.compile(
    r"\b(?:no longer|instead|from now on|stop|cancel\w*|except|unless|"
    r"(?:do not|don['’]?t|not) need)\b|不再|取消|除非",
    re.I,
)
# Folding splits contractions such as "don't" into "don t".
_NEGATION = re.compile(r"\b(?:never|not|no|cannot|dont|\w+n t|no longer)$")
_CONVERSATION = "coalesce(s.external_ref, s.id::text)"
_COPY = "d.kind = 'decision' AND d.lifecycle_state = 'active' AND d.retracted_at IS NULL"
# An old copy that its rule stands for now (``replace_copies``). Lists leave it out.
REPLACED_SQL = (
    "(d.kind = 'decision' AND d.lifecycle_state = 'superseded' AND d.standing_rule_id IS NOT NULL)"
)
_ANY_COPY = f"({_COPY} OR {REPLACED_SQL} AND d.retracted_at IS NULL)"
_FIRST = "00000000-0000-0000-0000-000000000000"
CLEAN_PAGE = 200


def load(conn: Any) -> dict[str, str]:
    """Keep newly approved rules without a carrier, but skip retired rules."""
    return dict(
        conn.execute(
            "SELECT t.words, t.rule_id::text FROM cmap.standing_rule_text t "
            "WHERE t.rule_id IS NOT NULL AND NOT EXISTS ("
            "SELECT 1 FROM cmap.decision_record d WHERE d.standing_rule_id = t.rule_id "
            "AND d.kind = 'rule' AND d.lifecycle_state IN ('reverted', 'superseded'))"
        ).fetchall()
    )


def _long_enough(words: str) -> bool:
    return len(words.split()) >= MIN_WORDS or len(re.findall("[\u4e00-\u9fff]", words)) >= MIN_CJK


def _rule_of_words(words: str, texts: Mapping[str, str]) -> str | None:
    if not _long_enough(words):
        return None
    holding = []
    for text in texts:
        before, match, _ = f" {text} ".partition(f" {words} ")
        if match and not _NEGATION.search(before):
            holding.append(text)
    # A wording can run over two lines of a notice; the closest one says which.
    return texts[min(holding, key=lambda t: (len(t), t))] if holding else None


def rule_of(kind: str, quote: str, passage: str, texts: Mapping[str, str]) -> str | None:
    """The rule this quote only repeats, or None when it is a decision."""
    if kind != "decision" or not texts:
        return None
    rule_id = _rule_of_words(_folded(quote), texts)
    if rule_id is None:
        return None
    at = _locate(passage, quote)
    if at < 0:
        return None
    end = at + len(quote)
    beside = (passage[max(0, at - NEARBY) : at], passage[end : end + NEARBY])
    if _NEGATION.search(_folded(beside[0])):
        return None
    return None if any(map(_CHANGES.search, beside)) else rule_id


def record_repeat(
    conn: Any, rule_id: str, chunk_id: str, source_id: str, quote: str, seen_at: Any, precision: str
) -> None:
    conn.execute(
        "INSERT INTO cmap.decision_repeat (rule_id, chunk_id, source_id, quote, seen_at, "
        "seen_at_precision) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (rule_id, chunk_id) "
        "DO UPDATE SET quote = EXCLUDED.quote, seen_at = EXCLUDED.seen_at, "
        "seen_at_precision = EXCLUDED.seen_at_precision",
        (rule_id, chunk_id, source_id, quote, seen_at, precision),
    )


def settle(conn: Any) -> int:
    """Quote every rule from a message everybody may open; hide it when none is left.

    Called in the step that closes or withdraws a source, and by every decisions
    job. Until it has run, readers already see nothing of a closed source.
    """
    open_sql, _ = source_visible_sql("s", None)
    changed = 0
    for rule_id, record_id, quote in conn.execute(
        "SELECT r.id::text, d.id::text, d.quote FROM cmap.standing_rule r "
        "LEFT JOIN cmap.decision_record d ON d.standing_rule_id = r.id AND d.kind = 'rule' "
        "LEFT JOIN cmap.source s ON s.id = d.source_id "
        f"WHERE d.id IS NULL OR d.retracted_at IS NOT NULL OR ({open_sql}) IS NOT TRUE "
        "OR NOT EXISTS (SELECT 1 FROM cmap.decision_repeat p WHERE p.rule_id = r.id "
        "AND p.chunk_id = d.chunk_id AND p.quote = d.quote) "
        "ORDER BY r.id FOR UPDATE OF r SKIP LOCKED"
    ).fetchall():
        carrier = conn.execute(
            "SELECT p.chunk_id, p.source_id, p.quote, p.seen_at, p.seen_at_precision "
            "FROM cmap.decision_repeat p JOIN cmap.source s ON s.id = p.source_id "
            f"WHERE p.rule_id = %s AND {open_sql} "
            "ORDER BY p.seen_at NULLS LAST, p.chunk_id LIMIT 1",
            (rule_id,),
        ).fetchone()
        if carrier is None:
            changed += conn.execute(
                "UPDATE cmap.decision_record SET retracted_at = now(), embedding = NULL "
                "WHERE id = %s AND retracted_at IS NULL",
                (record_id,),
            ).rowcount
            continue
        chunk_id, source_id, words, seen_at, precision = carrier
        if record_id is None:
            conn.execute(
                "INSERT INTO cmap.decision_record (kind, title, summary, quote, chunk_id, "
                "source_id, decided_at, decided_at_precision, confidence, subject_text, "
                "decider_text, standing_rule_id) "
                "VALUES ('rule', %s, %s, %s, %s, %s, %s, %s, 1, '', '', %s) "
                "ON CONFLICT (standing_rule_id) WHERE kind = 'rule' DO NOTHING",
                (words[:300], SUMMARY, words, chunk_id, source_id, seen_at, precision, rule_id),
            )
        else:
            conn.execute(
                "UPDATE cmap.decision_record SET title = %s, quote = %s, chunk_id = %s, "
                "source_id = %s, decided_at = %s, decided_at_precision = %s, retracted_at = NULL, "
                "embedding = CASE WHEN %s THEN embedding END WHERE id = %s",
                (words[:300], words, chunk_id, source_id, seen_at, precision, words == quote, record_id),
            )
        changed += 1
    return changed


def embed_missing(conn: Any, cfg: Settings) -> None:
    """Make the search vector of a rule whose words are new."""
    rows = conn.execute(
        "SELECT id, quote FROM cmap.decision_record WHERE kind = 'rule' AND embedding IS NULL "
        "AND retracted_at IS NULL FOR UPDATE SKIP LOCKED"
    ).fetchall()
    if not rows:
        return
    try:
        vectors = embed_texts([quote for _, quote in rows], cfg)
    except (EmbedError, ValueError) as exc:
        logger.warning("standing rule embed failed: %s", exc)  # the next job tries again
        return
    for (record_id, _), vector in zip(rows, vectors, strict=True):
        conn.execute(
            "UPDATE cmap.decision_record SET embedding = %s::vector WHERE id = %s",
            (vector_literal(vector), record_id),
        )


def repeats(conn: Any, rule_ids: Iterable[str], employee_id: str | None) -> dict[str, dict[str, Any]]:
    """In how many conversations this reader may open each rule stands, first and last."""
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    return {
        rule_id: {
            "conversations": count,
            "first": first.isoformat() if first else None,
            "last": last.isoformat() if last else None,
        }
        for rule_id, count, first, last in conn.execute(
            f"SELECT p.rule_id::text, count(DISTINCT {_CONVERSATION}), min(p.seen_at), max(p.seen_at) "
            "FROM cmap.decision_repeat p JOIN cmap.source s ON s.id = p.source_id "
            f"WHERE p.rule_id = ANY(%s::uuid[]) AND {vis_sql} GROUP BY 1",
            [list(rule_ids), *vis_params],
        ).fetchall()
    }


# ------------------------------------------------------------ proposing and deciding


def _runs(words: str) -> set[tuple[str, ...]]:
    w = words.split()
    return {tuple(w[i : i + 4]) for i in range(max(1, len(w) - 3))}


def propose(conn: Any) -> list[dict[str, Any]]:
    """Wordings of 20 or more conversations and 12 or more speakers, not yet decided on.

    Only ids and counts: the list goes into a public issue. ``near_rule`` is a
    rule that already holds most of the words, so that it gets one more wording
    instead of coming back as a near copy.
    """
    open_sql, _ = source_visible_sql("s", None)
    known = dict(
        conn.execute("SELECT words, rule_id::text FROM cmap.standing_rule_text").fetchall()
    )
    rules = load(conn)
    conversations: dict[str, set[str]] = defaultdict(set)
    quotes: dict[str, list[str]] = defaultdict(list)
    for quote, seen in conn.execute(
        f"SELECT d.quote, array_agg(DISTINCT {_CONVERSATION}) FROM cmap.decision_record d "
        f"JOIN cmap.source s ON s.id = d.source_id WHERE {_COPY} AND {open_sql} GROUP BY 1"
    ).fetchall():
        words = _folded(quote)
        if words not in known and _long_enough(words) and _rule_of_words(words, rules) is None:
            conversations[words].update(seen)
            quotes[words].append(quote)
    found = []
    for words, seen in conversations.items():
        if len(seen) < MIN_CONVERSATIONS:
            continue
        rows = conn.execute(
            "SELECT d.id::text, d.quote, c.text FROM cmap.decision_record d "
            "JOIN cmap.chunk c ON c.id = d.chunk_id JOIN cmap.source s ON s.id = d.source_id "
            f"WHERE d.quote = ANY(%s) AND {_COPY} AND {open_sql} ORDER BY d.id",
            (quotes[words],),
        ).fetchall()
        speakers = {_folded(speaker_of(text, quote) or "") for _, quote, text in rows} - {""}
        if len(speakers) < MIN_SPEAKERS:
            continue
        mine = _runs(words)
        near = max(rules, key=lambda w: len(mine & _runs(w)), default=None)
        shared = len(mine & _runs(near)) / len(mine) if near else 0.0
        found.append(
            {
                "example_record_id": rows[0][0],
                "conversations": len(seen),
                "speakers": len(speakers),
                "near_rule": rules[near] if near and shared >= NEAR else None,
            }
        )
    return sorted(found, key=lambda f: -f["conversations"])


def decide(
    conn: Any, record_ids: list[str], *, rule_id: str | None = None, decline: bool = False
) -> str | None:
    """Make the words of these records one rule, add them to ``rule_id``, or decline them.

    Old copies are only noted as repeats; the records stay as they are. Returns the rule.
    """
    # One approval at a time: each must see the wordings of the one before.
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('cmap.standing_rule'))")
    open_sql, _ = source_visible_sql("s", None)
    rows = conn.execute(
        "SELECT d.quote FROM cmap.decision_record d JOIN cmap.source s ON s.id = d.source_id "
        f"WHERE d.id = ANY(%s::uuid[]) AND d.retracted_at IS NULL AND {open_sql}",
        (record_ids,),
    ).fetchall()
    if not rows or len(rows) != len(set(record_ids)):
        raise ValueError("every example must be a stored record of a source everybody may open")
    wordings = {_folded(quote) for (quote,) in rows}
    if not all(map(_long_enough, wordings)):
        raise ValueError(f"a wording needs {MIN_WORDS} words or {MIN_CJK} Chinese characters")
    if decline:
        rule_id = None
    elif rule_id is None:
        # The same job run twice must not make the rule twice.
        known = conn.execute(
            "SELECT rule_id::text FROM cmap.standing_rule_text "
            "WHERE words = ANY(%s) AND rule_id IS NOT NULL ORDER BY created_at, words LIMIT 1",
            (list(wordings),),
        ).fetchone()
        rule_id = (
            known
            or conn.execute(
                "INSERT INTO cmap.standing_rule DEFAULT VALUES RETURNING id::text"
            ).fetchone()
        )[0]
    for words in sorted(wordings):
        conn.execute(
            "INSERT INTO cmap.standing_rule_text (words, rule_id) VALUES (%s, %s) "
            "ON CONFLICT (words) DO UPDATE SET rule_id = EXCLUDED.rule_id",
            (words, rule_id),
        )
    if rule_id is not None:
        for changed in sorted({rule_id, *_move_repeats(conn)}):
            _note_old_copies(conn, changed)
        _restore_other_notices(conn)
        settle(conn)
    return rule_id


def _move_repeats(conn: Any) -> set[str]:
    """Give each repeat to the rule its words belong to now; the rules that lost some.

    A new wording can stand inside a longer one of another rule, which until now
    held its copies.
    """
    texts = load(conn)
    lost = set()
    for held_by, quote in conn.execute(
        "SELECT rule_id::text, quote FROM cmap.decision_repeat UNION "
        f"SELECT d.standing_rule_id::text, d.quote FROM cmap.decision_record d WHERE {REPLACED_SQL}"
    ).fetchall():
        owner = _rule_of_words(_folded(quote), texts)
        if owner is None or owner == held_by:
            continue
        conn.execute(
            "INSERT INTO cmap.decision_repeat (rule_id, chunk_id, source_id, quote, seen_at, "
            "seen_at_precision) SELECT %s, chunk_id, source_id, quote, seen_at, seen_at_precision "
            "FROM cmap.decision_repeat WHERE rule_id = %s AND quote = %s "
            "ON CONFLICT (rule_id, chunk_id) DO NOTHING",
            (owner, held_by, quote),
        )
        conn.execute(
            "DELETE FROM cmap.decision_repeat WHERE rule_id = %s AND quote = %s", (held_by, quote)
        )
        conn.execute(
            f"UPDATE cmap.decision_record d SET standing_rule_id = %s WHERE {REPLACED_SQL} "
            "AND d.standing_rule_id = %s AND d.quote = %s",
            (owner, held_by, quote),
        )
        lost.add(held_by)
    return lost


def _restore_other_notices(conn: Any) -> None:
    """A fresh extraction keeps every quote, even when two shared one repeat row.

    Either quote may have been stored last. Check both after moves, and date
    each missing notice from its own message just as the extractor does.
    """
    from brain.extract.decisions import ChunkRow, SourceInfo, said_when
    from brain.read.writer import earlier_passages

    texts = load(conn)
    rows = conn.execute(
        "SELECT c.id::text, c.text, c.locator, s.id::text, s.origin, s.external_ref, "
        "s.effective_date, p.held, e.payload->'decisions' "
        "FROM (SELECT chunk_id, array_agg(rule_id::text) AS held FROM cmap.decision_repeat "
        "GROUP BY chunk_id) p JOIN cmap.chunk c ON c.id = p.chunk_id "
        "JOIN cmap.source s ON s.id = c.source_id "
        "JOIN cmap.extraction e ON e.chunk_id = c.id AND e.stage = 'decision' "
        "WHERE e.error IS NULL AND e.payload->'decisions'->1 IS NOT NULL "
        "AND s.retracted_at IS NULL"
    ).fetchall()
    for chunk_id, text, locator, source, origin, ref, day, held, items in rows:
        for item in items:
            quote = item.get("quote") or ""
            owner = rule_of(item.get("kind"), quote, text, texts)
            if owner is None or owner in held:
                continue
            chunk = ChunkRow(chunk_id, text, locator or {}, None)
            src = SourceInfo(source, origin, ref, day, "", False)
            before = earlier_passages(conn, [chunk_id]).get(chunk_id, [])
            _, at, precision = said_when(conn, src, chunk, before, quote)
            record_repeat(conn, owner, chunk_id, source, quote, at, precision)
            held.append(owner)


def _note_old_copies(conn: Any, rule_id: str) -> None:
    texts = load(conn)
    quotes = [
        quote
        for (quote,) in conn.execute(
            f"SELECT DISTINCT d.quote FROM cmap.decision_record d WHERE {_ANY_COPY}"
        ).fetchall()
        if _rule_of_words(_folded(quote), texts) == rule_id
    ]
    after = _FIRST
    while True:
        rows = conn.execute(
            "SELECT d.id::text, d.quote, d.chunk_id::text, d.source_id::text, d.decided_at, "
            "d.decided_at_precision, c.text FROM cmap.decision_record d "
            "JOIN cmap.chunk c ON c.id = d.chunk_id "
            f"WHERE d.quote = ANY(%s) AND {_ANY_COPY} AND d.id > %s::uuid ORDER BY d.id LIMIT %s",
            (quotes, after, PAGE),
        ).fetchall()
        for _, quote, chunk_id, source_id, at, precision, text in rows:
            if rule_of("decision", quote, text, texts) == rule_id:
                record_repeat(conn, rule_id, chunk_id, source_id, quote, at, precision)
        if len(rows) < PAGE:
            return
        after = rows[-1][0]


# ------------------------------------------------------------ the old copies


def replace_copies(conn: Any, limit: int) -> int:
    """Let the rules stand for up to ``limit`` old copies of their notices; how many it did.

    Only a decision that the extractor wrote, that nobody changed or refers to, and
    that ``rule_of`` still calls a copy of a rule people can see. The record keeps
    every word, its passage and its source. It is marked superseded and loses its
    search vector: a marked copy that stays in the vector index takes the place of
    real hits (2026-12-31: all 60 test searches near a notice came up short).
    Commits after every page. ``restore_copies`` takes all of it back.
    """
    done, after = 0, _FIRST
    while done < limit:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('cmap.standing_rule'))")
        texts = load(conn)
        shown = {
            rule_id
            for (rule_id,) in conn.execute(
                "SELECT standing_rule_id::text FROM cmap.decision_record "
                "WHERE kind = 'rule' AND lifecycle_state = 'active' AND retracted_at IS NULL"
            ).fetchall()
        }
        rows = conn.execute(
            "SELECT d.id::text, d.quote, c.text, ARRAY(SELECT p.rule_id::text "
            "FROM cmap.decision_repeat p WHERE p.chunk_id = d.chunk_id) "
            "FROM cmap.decision_record d JOIN cmap.chunk c ON c.id = d.chunk_id "
            f"WHERE {_COPY} AND d.standing_rule_id IS NULL AND d.superseded_by IS NULL "
            "AND d.prompt_hash <> '' AND d.id > %s::uuid AND d.id NOT IN "
            "(SELECT superseded_by FROM cmap.decision_record WHERE superseded_by IS NOT NULL) "
            "ORDER BY d.id LIMIT %s FOR UPDATE OF d",
            (after, CLEAN_PAGE),
        ).fetchall()
        copies = [
            (record_id, rule_id)
            for record_id, quote, text, held in rows
            if (rule_id := rule_of("decision", quote, text, texts)) in shown and rule_id in held
        ][: limit - done]
        if copies:
            ids, rule_ids = map(list, zip(*copies, strict=True))
            done += conn.execute(
                "UPDATE cmap.decision_record d SET lifecycle_state = 'superseded', "
                "standing_rule_id = v.rule_id, embedding = NULL "
                "FROM unnest(%s::uuid[], %s::uuid[]) AS v(id, rule_id) WHERE d.id = v.id",
                (ids, rule_ids),
            ).rowcount
        conn.commit()
        if len(rows) < CLEAN_PAGE:
            break
        after = rows[-1][0]
    logger.info("standing rules: %s old copies replaced", done)
    return done


def restore_copies(conn: Any, cfg: Settings, rule_id: str | None = None) -> int:
    """Undo ``replace_copies``, for one rule or all: active again, with a search vector."""
    from brain.extract.decisions import record_embed_text

    done = 0
    while True:
        rows = conn.execute(
            "SELECT d.id::text, d.retracted_at IS NULL, d.summary, d.condition_text, d.outcome_text "
            f"FROM cmap.decision_record d WHERE {REPLACED_SQL} "
            "AND (%s::uuid IS NULL OR d.standing_rule_id = %s::uuid) ORDER BY d.id LIMIT %s",
            (rule_id, rule_id, CLEAN_PAGE),
        ).fetchall()
        conn.commit()  # no transaction stays open during the model call
        if not rows:
            logger.info("standing rules: %s old copies restored", done)
            return done
        live = [(row[0], record_embed_text(*row[2:])) for row in rows if row[1]]
        vectors = embed_texts([text for _, text in live], cfg) if live else []
        new = {
            record_id: vector_literal(vector)
            for (record_id, _), vector in zip(live, vectors, strict=True)
        }
        done += conn.execute(
            "UPDATE cmap.decision_record d SET lifecycle_state = 'active', standing_rule_id = NULL, "
            "embedding = CASE WHEN d.retracted_at IS NULL THEN v.vector::vector END "
            f"FROM unnest(%s::uuid[], %s::text[]) AS v(id, vector) WHERE d.id = v.id AND {REPLACED_SQL}",
            ([row[0] for row in rows], [new.get(row[0]) for row in rows]),
        ).rowcount
        conn.commit()
