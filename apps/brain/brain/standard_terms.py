"""POP's glossary page → the words The Oracle writes with (popcre/shared-db#8064).

The one kept copy is ``standard-terms.md`` in the POP Business Logic Library.
The library sync (``brain/intake/business_rules.py``) hands the page over on every
run and ``sync_page`` mirrors its tables into ``cmap.business_term``. Prompts get
the words through ``brain.constitution``, and ``in_pop_words`` corrects what a model
still wrote. A word stops being replaced when the page stops barring it.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

PAGE = "docs/business-rules/standard-terms.md"
# The row whose barred words mean "a yes", whatever is being approved.
APPROVAL = "approval"

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_COUNT = re.compile(r"\s*\([\d,]+(?: uses)?\)")
_BARRED = re.compile(r'"([^"]+)"')


# ------------------------------------------------------------------ the page


def normalize_term(term: str) -> str:
    folded = unicodedata.normalize("NFKC", term or "").casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s/&+-]", " ", folded)).strip()


def _plain(cell: str) -> str:
    text = _COUNT.sub("", _LINK.sub(r"\1", cell)).replace("**", "").replace("`", "")
    text = re.sub(r"\s+", " ", text).strip()
    return "" if text.casefold() in ("none", "none set") else text


def parse_page(md: str) -> list[dict[str, Any]]:
    """Every term in the page's tables: term, definition, aliases, avoid.

    Columns are found by their headings. A cell naming two terms gives two rows.
    """
    terms: dict[str, dict[str, Any]] = {}
    header: list[str] | None = None
    for line in md.splitlines():
        if not line.startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            header = [c.casefold().removeprefix("standard ") for c in cells]
            continue
        row = dict(zip(header, cells, strict=False))
        definition = _plain(row.get("meaning", ""))
        names = [_plain(name) for name in _BOLD.findall(row.get("term", ""))]
        aliases = [a.strip() for a in _plain(row.get("also fine", "")).split(",")]
        for name in names:
            if definition and normalize_term(name):
                terms.setdefault(
                    normalize_term(name),
                    {
                        "term": name,
                        "definition": definition,
                        "aliases": [a for a in aliases if a] if len(names) == 1 else [],
                        "avoid": _plain(row.get("do not use", "")),
                    },
                )
    return list(terms.values())


def sync_page(conn: Any, md: str) -> dict[str, int]:
    """Make ``cmap.business_term`` say what the page says. The caller commits.

    The page wins over a proposed or edited row of the same name. A term taken off
    the page is deprecated, and so is a proposed row that is only another name for
    a term on it.
    """
    terms = parse_page(md)
    if not terms:
        logger.warning("glossary page has no readable terms; the stored ones stay")
        return {"terms": 0, "written": 0, "removed": 0, "duplicates": 0}
    written = 0
    for item in terms:
        written += conn.execute(
            "INSERT INTO cmap.business_term AS t (term, normalized_term, definition, "
            "aliases, avoid, status, from_page) "
            "VALUES (%s, %s, %s, %s::text[], %s, 'canonical', true) "
            "ON CONFLICT (normalized_term) DO UPDATE SET term = EXCLUDED.term, "
            "definition = EXCLUDED.definition, aliases = EXCLUDED.aliases, "
            "avoid = EXCLUDED.avoid, status = 'canonical', from_page = true, "
            # The page is the evidence: a withdrawn message must not hide the term.
            "evidence_source_ids = '{}', updated_by = NULL, version = t.version + 1, "
            "updated_at = now() "
            "WHERE (t.term, t.definition, t.aliases, t.avoid, t.status, t.from_page) "
            "IS DISTINCT FROM (EXCLUDED.term, EXCLUDED.definition, EXCLUDED.aliases, "
            "EXCLUDED.avoid, EXCLUDED.status, EXCLUDED.from_page)",
            (
                item["term"],
                normalize_term(item["term"]),
                item["definition"],
                item["aliases"],
                item["avoid"],
            ),
        ).rowcount
    keys = {normalize_term(item["term"]) for item in terms}
    names = keys | {normalize_term(a) for item in terms for a in item["aliases"]}
    removed: list[str] = []
    duplicates: list[str] = []
    for term_id, term, aliases, key, status, from_page in conn.execute(
        "SELECT id::text, term, aliases, normalized_term, status, from_page "
        "FROM cmap.business_term WHERE status <> 'deprecated'"
    ).fetchall():
        if from_page and key not in keys:
            removed.append(term_id)
        elif status == "proposed" and names & {
            normalize_term(name) for name in (term, *(aliases or []))
        }:
            duplicates.append(term_id)
    if removed or duplicates:
        conn.execute(
            "UPDATE cmap.business_term SET status = 'deprecated', version = version + 1, "
            "updated_at = now() WHERE id = ANY(%s::uuid[])",
            (removed + duplicates,),
        )
    return {
        "terms": len(terms),
        "written": written,
        "removed": len(removed),
        "duplicates": len(duplicates),
    }


# ----------------------------------------------------------------- the words


def barred_words(avoid: str) -> list[str]:
    """The quoted words of a "Do not use" cell."""
    return _BARRED.findall(avoid or "")


def approval_words(terms: list[dict[str, Any]]) -> frozenset[str]:
    """The barred words for an approval, as the page has them now."""
    return frozenset(
        word.casefold()
        for term in terms
        if term["term"].casefold() == APPROVAL
        for word in barred_words(term.get("avoid", ""))
    )


# "the sign off", "a final go ahead": with no hyphen, only these make it a noun.
_LEAD = (
    r"(?<![\w-])(?P<lead>(?:(?:an?|the|this|that|its|their|your|final|internal|formal"
    r"|written) )+)"
)
_ENDINGS = {"": "", "s": "s", "ed": "d", "ing": "ing"}


def _noun(match: re.Match[str]) -> str:
    found = match.groupdict()
    return f"{found.get('lead') or ''}approval{(found['many'] or '').lower()}"


def _verb(match: re.Match[str]) -> str:
    end = match["end"].lower()
    tail = match["tail"] or ""
    # "signs off that it is complete" is a confirmation; "signs off on it" approves it.
    if tail.strip().lower() == "that":
        return f"confirm{end}{tail}"
    stem = "approv" if end == "ing" else "approve"
    return stem + _ENDINGS[end]


# How each barred word is written in a sentence. Used only while the page bars it.
# "clearance" is not here: customs clearance is right, and no pattern can tell the
# two apart. The prompt tells the model about it.
_FORMS: dict[str, list[tuple[re.Pattern[str], Callable[[re.Match[str]], str]]]] = {
    "sign-off": [
        (re.compile(_LEAD + r"sign off(?P<many>s?)\b", re.I), _noun),
        (re.compile(r"\bsign-?off(?P<many>s?)\b", re.I), _noun),
        (
            re.compile(r"\bsign(?P<end>s|ed|ing|)[- ]off\b(?P<tail> (?:on|that)\b)?", re.I),
            _verb,
        ),
    ],
    "go-ahead": [
        (re.compile(_LEAD + r"go ahead(?P<many>s?)\b", re.I), _noun),
        (re.compile(r"\bgo-ahead(?P<many>s?)\b", re.I), _noun),
    ],
    # "the green light" alone may be a lamp: POP sells them.
    "green light": [
        (
            re.compile(
                r"\b(?P<lead>(?:giv(?:e|es|en|ing)|gave|gets?|got|getting) "
                r"(?:(?:the|a|final) )*)green[- ]light(?P<many>s?)\b",
                re.I,
            ),
            _noun,
        ),
        (re.compile(r"\bgreenlight(?P<end>s|ed|ing|)\b(?P<tail> that\b)?", re.I), _verb),
    ],
}
# Somebody's own words, or names taken from the records. Left exactly as they stand;
# when in doubt a passage stays, because the prompt has already asked for POP's words.
_KEPT = re.compile(
    # Quotations. One that never closes runs to the end of its line.
    r"“[^”]*”|“[^\n]*|\"[^\"\n]*\"|\"[^\n]*|‘[^’\n]*’(?!\w)|‘[^\n]*|`[^`\n]*`"
    r"|「[^」]*」|「[^\n]*|«[^»]*»|«[^\n]*"
    # A block quote, a table row, a link, a line with Chinese in it.
    r"|^[ \t]*[>|][^\n]*|\[[^\]\n]*\]\([^)\n]*\)|^[^\n]*[\u4e00-\u9fff][^\n]*"
    # A sentence that names a status, and what a person is reported to have said.
    r"|[^.!?\n]*\bstatus(?:es)?\b[^.!?\n]*"
    r"|\b(?:wrote|writes|said|says|told|tells|stated|states|replied|replies|reported"
    r"|reports|asked|asks|confirmed|confirms|mentioned|mentions|noted|notes|added"
    r"|according to)\b[^.!?\n]*"
    # The steps after the opening that contradictions.py writes.
    r"|(?:In what order do these steps actually happen|PRECEDES cycle):[\s\S]*",
    re.M | re.I,
)
# The end of an e-mail, not an approval.
_MAIL = re.compile(
    r"\b(?:e-?mails?|signatures?|greetings?|closings?)\W+(?:\w+\W+){0,2}$", re.I
)


def _is_name(text: str, start: int) -> bool:
    """A capital inside a sentence: the name of a document, field or step."""
    before = text[:start].rstrip()
    return text[start].isupper() and bool(before) and before[-1] not in ".!?:\n*#-"


def _reword(text: str, barred: frozenset[str]) -> str:
    whole = text
    for word, forms in _FORMS.items():
        if word not in barred:
            continue
        for pattern, change in forms:
            done = 0
            out: list[str] = []
            for match in pattern.finditer(text):
                starts = match.start() + len(match.groupdict().get("lead") or "")
                if _is_name(text, starts) or _MAIL.search(text[: match.start()]):
                    continue
                new = change(match)
                if match[0][0].isupper():
                    new = new[0].upper() + new[1:]
                out += [text[done : match.start()], new]
                done = match.end()
            text = "".join([*out, text[done:]])
    if text == whole:
        return text
    # "approval sign-off" and "approvals and sign-offs" now say it twice.
    text = re.sub(r"\b(approvals?)(?:(?: | and | or |/)approvals?\b)+", r"\1", text, flags=re.I)
    return re.sub(r"\b([Aa]) (?=approv(?:al|ed)\b)", r"\1n ", text)


def in_pop_words(text: str, barred: frozenset[str]) -> str:
    """``text`` with barred words for an approval replaced, outside quotations.

    ``barred`` is ``approval_words``. Quotations, reported speech, table rows, links,
    Chinese lines, statuses, the names of documents and steps, and the sign-off of
    an e-mail stay as they are.
    """
    if not barred or not text:
        return text
    out: list[str] = []
    at = 0
    for kept in _KEPT.finditer(text):
        out += [_reword(text[at : kept.start()], barred), kept[0]]
        at = kept.end()
    return "".join([*out, _reword(text[at:], barred)])
