"""Normalisation of extracted mention names (plan step 4).

``normalize_name`` is what lets "Jessica's", "the licensor sign-off" and
"Exceptions" meet their other spellings later: casefold, strip punctuation,
collapse spaces, drop a leading "the" and honorifics, and singularise a
trailing "s" for everything except Person names (plan step 4, point 2).
"""

from __future__ import annotations

import re
import string

from brain.lang import is_cjk

HONORIFICS = frozenset({"mr", "mrs", "ms", "miss", "mx", "dr", "prof", "sir", "madam"})

_PUNCT_TABLE = str.maketrans(
    "", "", string.punctuation + "，。、；：？！（）【】「」『』“”‘’《》〈〉～…"
)
_WHITESPACE = re.compile(r"\s+")
# What a mail program calls a picture inside an email: "cid:image054.png@01DD97BE.CE398740",
# "image054.png", or such a code cut at a passage's edge ("054.png@01DD97BE.CE398740").
# The same "image001.png" is another picture in the next email, so it names nothing (#3071).
_PICTURE_ENDING = r"\.(?:png|jpe?g|gif|bmp|emz|wmz|tiff?|svg)"
_PICTURE_CODE = re.compile(
    r"[\[<(\s]*(?:"
    r"cid:(?!\d+\W*$)\S+"  # digits alone may be a customer's number
    rf"|image\d+{_PICTURE_ENDING}(?:@[0-9a-f.]+)?"
    rf"|\d+{_PICTURE_ENDING}@[0-9a-f]{{8}}\.[0-9a-f]{{8}}"
    r")[\]>)\s]*",
    re.IGNORECASE,
)

# The kinds of name that are companies, so whose web address is not their name.
_COMPANY_TYPES = frozenset({"Customer", "Licensor", "Vendor"})
_DOMAIN = re.compile(
    r"(?P<scheme>https?://)?(?:www\.)?(?P<domain>(?:[a-z0-9-]+\.)+[a-z]{2,})/?", re.IGNORECASE
)
_IN_ADDRESS = re.compile(r"(?:@|://)[\w.-]*$")
_ADDRESS_GOES_ON = re.compile(r"/[a-z0-9?#]")


def _singularise(word: str) -> str:
    """Return the singular of a simple English trailing-s plural.

    Words that merely end in s ("process", "status", "bus") keep their s, so
    normalisation never mangles the entity vocabulary itself.
    """
    if len(word) <= 3:
        return word
    if word.endswith(("ss", "us", "is", "ics")):
        return word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes", "zes", "ches", "shes")):
        return word[:-2]
    if word.endswith("s"):
        return word[:-1]
    return word


def is_picture_code(surface: str) -> bool:
    """True for the code of a picture inside an email; never for a real file name."""
    return _PICTURE_CODE.fullmatch(surface) is not None


def _only_in_addresses(surface: str, quote: str) -> bool:
    """Whether each place the quote has the text is part of a mail address or link."""
    places = [m.span() for m in re.finditer(re.escape(surface), quote, re.IGNORECASE)]
    return bool(places) and all(
        _IN_ADDRESS.search(quote[:start]) or _ADDRESS_GOES_ON.match(quote, end)
        for start, end in places
    )


def normalize_mention(surface: str, entity_type: str, quote: str) -> str:
    """The normalised name of one mention, told apart from a mere web address.

    Without punctuation "walmart.com" in a product link is the same text as
    "WAL-MART.COM", a customer of its own. The link was read first and joined the
    Wal-Mart stores, and 3,121 mentions of the customer followed it there (#3071).
    So a company's domain inside an address keeps a key of its own.
    """
    text = surface.strip()
    found = _DOMAIN.fullmatch(text) if entity_type in _COMPANY_TYPES else None
    if found and (found["scheme"] or _only_in_addresses(text, quote)):
        return f"web {found['domain'].casefold()}"
    return normalize_name(surface, entity_type)


def normalize_name(surface: str, entity_type: str) -> str:
    """Return the normalised form of one mention surface name."""
    text = surface.casefold().translate(_PUNCT_TABLE)
    text = _WHITESPACE.sub(" ", text).strip()
    words = text.split()
    while words and words[0] == "the":
        words.pop(0)
    if words and words[0] in HONORIFICS:
        words.pop(0)
    if entity_type != "Person":
        words = [
            word if any(is_cjk(ch) for ch in word) else _singularise(word)
            for word in words
        ]
    return " ".join(words)
