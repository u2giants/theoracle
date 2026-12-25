"""Lexical query building and rank fusion for hybrid retrieval (#768 Step 5.1).

The lexical arm never requires every question word: ``websearch_to_tsquery``
and ``plainto_tsquery`` AND all terms, so a normal-length question would match
nothing. Instead the question's distinct non-stopword words are OR-combined
for the ``english`` columns, and code-like tokens (SKU / PO / licensor /
ticket numbers, anything with a digit) plus CJK bigrams are OR-combined for
the ``simple`` columns, which keep codes and Chinese text unstemmed.
"""

from __future__ import annotations

import re
from typing import Any

RRF_K = 60
LEXICAL_TOP_N = 20
MAX_TERMS = 24
MAX_CODES = 8
MAX_CJK_GRAMS = 16

_STOPWORDS = frozenset(
    """
    a about above after again against all am an and any are as at be because
    been before being below between both but by can could did do does doing
    down during each few for from further had has have having he her here hers
    herself him himself his how i if in into is it its itself just me more most
    my myself no nor not now of off on once only or other our ours ourselves out
    over own same she should so some such than that the their theirs them
    themselves then there these they this those through to too under until up
    very was we were what when where which while who whom why will with would
    you your yours yourself yourselves please also
    our us one there's what's who's whats does did done doing
    """.split()
)

_WORD = re.compile(r"[A-Za-z][A-Za-z']*[A-Za-z]")
# Any token with a digit, or a typical code shape (PO-1234, SKU#55, ABC-12).
_CODE = re.compile(r"(?<![\w-])[A-Za-z0-9][A-Za-z0-9_\-/#.]*[A-Za-z0-9](?![\w-])")
_DATE = re.compile(r"\b(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{2,4})\b")
_CJK_RUN = re.compile(r"[㐀-䶿一-鿿豈-﫿]+")
_CJK_STOP = frozenset("的是在了吗呢吧啊谁什么怎么为何哪里如何和与或及")


def question_terms(question: str) -> list[str]:
    """Distinct lower-case non-stopword English words (letters only, len ≥ 3)."""
    terms: list[str] = []
    for match in _WORD.finditer(question):
        word = match.group(0).lower().replace("'", "")
        if len(word) < 3 or word in _STOPWORDS or word in terms:
            continue
        terms.append(word)
    return terms[:MAX_TERMS]


def code_tokens(question: str, *, limit: int | None = MAX_CODES) -> list[str]:
    """Code-like tokens: any token containing a digit (SKU, PO, ticket, date)."""
    codes: list[str] = []
    for match in _CODE.finditer(question):
        token = match.group(0).strip(".#/")
        if not any(ch.isdigit() for ch in token):
            continue
        if token.lower() not in codes:
            codes.append(token.lower())
    return codes[:limit]


def cjk_bigrams(question: str) -> list[str]:
    """Distinct CJK bigrams of the question, skipping grammar characters."""
    grams: list[str] = []
    for run in _CJK_RUN.findall(question):
        chars = [ch for ch in run if ch not in _CJK_STOP] if len(run) > 2 else list(run)
        if len(chars) == 1:
            candidates = chars
        else:
            candidates = ["".join(chars[i : i + 2]) for i in range(len(chars) - 1)]
        for gram in candidates:
            if gram not in grams:
                grams.append(gram)
    return grams[:MAX_CJK_GRAMS]


def has_code_or_date(question: str) -> bool:
    """True when the question names an exact code, SKU, PO number or date."""
    return bool(code_tokens(question)) or bool(_DATE.search(question))


def english_query(question: str) -> str | None:
    """``to_tsquery('english', …)`` text OR-combining the question's words."""
    terms = question_terms(question)
    return " | ".join(terms) if terms else None


def simple_query_sql(question: str) -> tuple[str, list[Any]] | None:
    """SQL expression (and params) for the ``simple`` arm, OR-combined.

    Codes go through ``plainto_tsquery('simple', …)`` so they are split exactly
    like the stored ``fts_simple`` column (``PO-4471`` → ``po & -4471``); CJK
    bigrams and the plain words are prefix terms (the ``simple`` parser keeps a
    whole CJK run as one token, so a prefix is how a run is matched).
    """
    parts: list[str] = []
    params: list[Any] = []
    for code in code_tokens(question):
        parts.append("plainto_tsquery('simple', %s)")
        params.append(code)
    prefix = [f"{gram}:*" for gram in cjk_bigrams(question)]
    if prefix:
        parts.append("to_tsquery('simple', %s)")
        params.append(" | ".join(prefix))
    if not parts:
        return None
    return "(" + " || ".join(parts) + ")", params


def simple_queries(question: str) -> list[tuple[str, list[Any]]]:
    """The ``simple`` arm split per code, plus one for the CJK bigrams."""
    queries: list[tuple[str, list[Any]]] = [
        ("plainto_tsquery('simple', %s)", [code]) for code in code_tokens(question)
    ]
    prefix = [f"{gram}:*" for gram in cjk_bigrams(question)]
    if prefix:
        queries.append(("to_tsquery('simple', %s)", [" | ".join(prefix)]))
    return queries


# Entities whose name is written in the question (one parameter per part; each
# part matches one partial index).
# #1920: testing every name is slow, so the question is turned round: each of
# its pieces is looked up as a name (sql/143). Names over 200 characters, about
# a hundred, are tested directly (sql/144). Both give what the test gives.
NAME_PIECE_CHARS = 200
# Pieces grow with the question: 1,000 characters take about 2 s, 2,000 about
# 6 s. A longer question uses the test over every name instead.
NAME_LOOKUP_MAX_QUESTION = 1000
NAME_LOOKUP_INDEXES = ("entity_name_pieces_idx", "entity_name_over_200_idx")
NAME_LOOKUP_SQL = (
    "SELECT id FROM cmap.entity WHERE canonical_name <> '' "
    f"AND length(lower(canonical_name)) <= {NAME_PIECE_CHARS} "
    "AND lower(canonical_name) = ANY(ARRAY("
    "SELECT DISTINCT substr(x.q, i, n) FROM (SELECT lower(%s::text) AS q) x, "
    "generate_series(1, length(x.q)) i, "
    f"generate_series(1, least({NAME_PIECE_CHARS}, length(x.q) - i + 1)) n))",
    "SELECT id FROM cmap.entity "
    f"WHERE length(lower(canonical_name)) > {NAME_PIECE_CHARS} "
    "AND strpos(lower(%s), lower(canonical_name)) > 0",
)
# The test over every name, used until the indexes above are built and for very
# long questions. Two parts so each matches one partial index (sql/097, 098):
# names short enough for a B-tree entry are read from the index alone.
NAME_SCAN_SQL = (
    "SELECT id FROM cmap.entity WHERE canonical_name <> '' "
    "AND octet_length(canonical_name) <= 2000 "
    "AND strpos(lower(%s), lower(canonical_name)) > 0",
    "SELECT id FROM cmap.entity WHERE octet_length(canonical_name) > 2000 "
    "AND strpos(lower(%s), lower(canonical_name)) > 0",
)


def named_in_question_sql(question: str, indexed: bool) -> tuple[str, str]:
    """The two parts that find the names written in ``question``."""
    if indexed and len(question) <= NAME_LOOKUP_MAX_QUESTION:
        return NAME_LOOKUP_SQL
    return NAME_SCAN_SQL


def entity_query_sql(question: str) -> tuple[str, list[Any]] | None:
    """The ``simple`` query for entity names: codes, CJK bigrams and words."""
    base = simple_query_sql(question)
    words = question_terms(question)
    parts: list[str] = []
    params: list[Any] = []
    if base is not None:
        parts.append(base[0])
        params.extend(base[1])
    if words:
        parts.append("to_tsquery('simple', %s)")
        params.append(" | ".join(words))
    if not parts:
        return None
    return "(" + " || ".join(parts) + ")", params


def rrf(ranks: list[int | None]) -> float:
    """Reciprocal Rank Fusion over 1-based ranks; a missing rank adds nothing."""
    return sum(1.0 / (RRF_K + rank) for rank in ranks if rank is not None)
