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
