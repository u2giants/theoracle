"""A product name with one item code never joins an entry that has only other codes.

A SKU is POP's code for one item (popcre/shared-db, docs/business-rules/
standard-terms.md), so two real codes are two items (#3235). On 2026-12-31, 320
Product entries held two or more real codes, nearly all from a model's answer.

Only a code in DesignFlow's item list counts. A misread or cut code, an RFQ or a
container number is in no list, so such a name is matched as before.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable, Set

import psycopg

from brain.config import get_settings
from brain.db import NETWORK_LIMITS
from brain.extract.normalize import normalize_name

logger = logging.getLogger(__name__)

CODE_LENGTH = 11
KEEP_SECONDS = 6 * 3600.0
RETRY_SECONDS = 600.0
ITEM_CODES_SQL = (
    'SELECT DISTINCT btrim(item_num_id) FROM dflow_prod."itemHeader" '
    "WHERE length(btrim(item_num_id)) = %s"
)

_lock = threading.Lock()
_codes: frozenset[str] = frozenset()
_read_again_at = 0.0


def _is_code(word: str) -> bool:
    return len(word) == CODE_LENGTH and word.isalnum() and not word.isalpha()


def item_codes() -> frozenset[str]:
    """The full item codes in DesignFlow, as linking writes names.

    Without the list no name is refused. After a failed read the last one stays.
    """
    global _codes, _read_again_at
    cfg = get_settings()
    url = cfg.order_history_database_url or cfg.dflow_directory_database_url
    if not url:
        return frozenset()
    with _lock:
        if time.monotonic() < _read_again_at:
            return _codes
        try:
            with psycopg.connect(url, connect_timeout=10, **NETWORK_LIMITS) as src:
                src.read_only = True
                rows = src.execute(ITEM_CODES_SQL, (CODE_LENGTH,)).fetchall()
            names = (normalize_name(str(row[0]), "Product") for row in rows)
            _codes = frozenset(name for name in names if _is_code(name))
            _read_again_at = time.monotonic() + KEEP_SECONDS
            logger.info("read %d item codes from DesignFlow", len(_codes))
        except psycopg.Error:
            logger.exception("item codes were not read; %d known codes stay in use", len(_codes))
            _read_again_at = time.monotonic() + RETRY_SECONDS
        return _codes


def codes_in_name(name: str, known: Set[str]) -> set[str]:
    """Normalization removes punctuation, so a code can sit inside a longer word."""
    if not known:
        return set()
    return {
        code
        for word in name.split()
        for start in range(len(word) - CODE_LENGTH + 1)
        if (code := word[start : start + CODE_LENGTH]) in known
    }


def another_item(name: str, entity_names: Iterable[str], known: Set[str]) -> bool:
    """True when the name and the entry have real item codes, and none in common."""
    codes = codes_in_name(name, known)
    if not codes:
        return False
    own = {code for other in entity_names for code in codes_in_name(other, known)}
    return bool(own) and not codes & own
