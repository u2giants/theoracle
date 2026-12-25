"""In-memory alias and lexical indexes, and nearest entities, for entity linking (#768)."""

from __future__ import annotations

import logging
import struct
from collections import Counter, defaultdict
from collections.abc import Callable
from typing import Any

import numpy as np
import psycopg

from brain.extract.normalize import normalize_name
from brain.text_util import simplified_fold

logger = logging.getLogger(__name__)

_LEXICAL_MIN_COMPACT = 3
_LEXICAL_MIN_LEN = 6


def _compact(name: str) -> str:
    return "".join(char for char in simplified_fold(name).casefold() if char.isalnum())


class LexicalTypeIndex:
    """Exact candidate pre-filter for ``names_related`` within one ``entity_type``.

    Every alias ``(entity_id, normalized_name)`` is indexed by compact form,
    word/trigram overlap, abbreviation key, and character bigrams. Any pair
    passing ``names_related`` is guaranteed to appear in the candidate set, which
    is then filtered by the caller's exact ``names_related`` predicate.
    """

    def __init__(self) -> None:
        self.entries: list[tuple[str, str, str]] = []  # (entity_id, norm, compact)
        self._by_compact: dict[str, list[int]] = defaultdict(list)
        self._word_exact: dict[str, list[int]] = defaultdict(list)
        self._word_trigram: dict[str, list[int]] = defaultdict(list)
        self._max_short_word: dict[str, list[int]] = defaultdict(list)
        self._max_word_prefix3: dict[str, list[int]] = defaultdict(list)
        self._by_abbrev: dict[tuple[str, str], list[int]] = defaultdict(list)
        self._by_bigram: dict[str, list[tuple[int, int]]] = defaultdict(list)

    def add(self, entity_id: str, normalized_name: str) -> None:
        ca = _compact(normalized_name)
        if not ca:
            return
        idx = len(self.entries)
        self.entries.append((entity_id, normalized_name, ca))
        self._by_compact[ca].append(idx)

        words = normalized_name.casefold().split()
        if words:
            seen_exact: set[str] = set()
            seen_tri: set[str] = set()
            for word in words:
                if len(word) < 3:
                    if word not in seen_exact:
                        seen_exact.add(word)
                        self._word_exact[word].append(idx)
                else:
                    for pos in range(len(word) - 2):
                        tri = word[pos : pos + 3]
                        if tri not in seen_tri:
                            seen_tri.add(tri)
                            self._word_trigram[tri].append(idx)
            longest = max(words, key=len)
            if len(longest) < 3:
                self._max_short_word[longest].append(idx)
            else:
                self._max_word_prefix3[longest[:3]].append(idx)

        if len(ca) >= 4:
            self._by_abbrev[(ca[0], ca[-3:])].append(idx)

        if len(ca) >= _LEXICAL_MIN_LEN:
            counts = Counter(ca[i : i + 2] for i in range(len(ca) - 1))
            for bg, cnt in counts.items():
                self._by_bigram[bg].append((idx, cnt))

    def candidates(
        self,
        normalized_name: str,
        predicate: Callable[[str, str], bool],
    ) -> list[str]:
        """Return deduplicated ``entity_id``s matching ``predicate(normalized_name, alias)``."""
        cq = _compact(normalized_name)
        if not cq:
            return []
        candidate_idxs: set[int] = set(self._by_compact.get(cq, ()))

        words_q = normalized_name.casefold().split()
        if words_q:
            # Direction 1: every query word inside some alias word.
            postings: list[set[int]] = []
            for qw in words_q:
                if len(qw) < 3:
                    hits = set(self._word_exact.get(qw, ()))
                else:
                    hits = set(self._word_trigram.get(qw[:3], ()))
                    if len(qw) > 3 and hits:
                        hits &= set(self._word_trigram.get(qw[-3:], ()))
                if not hits:
                    postings = []
                    break
                postings.append(hits)
            if postings:
                postings.sort(key=len)
                common = set(postings[0])
                for s in postings[1:]:
                    common &= s
                    if not common:
                        break
                candidate_idxs.update(common)

            # Direction 2: every alias word (including its longest) inside some query word.
            for qw in words_q:
                if len(qw) < 3:
                    candidate_idxs.update(self._max_short_word.get(qw, ()))
                else:
                    for pos in range(len(qw) - 2):
                        candidate_idxs.update(
                            self._max_word_prefix3.get(qw[pos : pos + 3], ())
                        )

        if len(cq) >= 4:
            candidate_idxs.update(self._by_abbrev.get((cq[0], cq[-3:]), ()))

        lq = len(cq)
        if lq >= _LEXICAL_MIN_LEN:
            q_bigrams = Counter(cq[i : i + 2] for i in range(lq - 1))
            overlap_counts: dict[int, int] = defaultdict(int)
            for bg, q_cnt in q_bigrams.items():
                for idx, a_cnt in self._by_bigram.get(bg, ()):
                    overlap_counts[idx] += q_cnt if q_cnt < a_cnt else a_cnt
            for idx, shared in overlap_counts.items():
                if idx in candidate_idxs:
                    continue
                la = len(self.entries[idx][2])
                if la < _LEXICAL_MIN_LEN:
                    continue
                if 5 * min(lq, la) < 2 * (lq + la):
                    continue
                total = lq + la
                min_matches = (2 * total + 4) // 5
                min_bigrams = 3 * min_matches - total - 1
                if shared >= min_bigrams:
                    candidate_idxs.add(idx)

        seen_entities: list[str] = []
        seen_set: set[str] = set()
        for idx in sorted(candidate_idxs):
            entity_id, alias_name, _ = self.entries[idx]
            if entity_id in seen_set:
                continue
            if predicate(normalized_name, alias_name):
                seen_set.add(entity_id)
                seen_entities.append(entity_id)
        return seen_entities


class ResolveIndex:
    """In-memory snapshot of ``cmap.entity`` and ``cmap.entity_alias`` for one resolve run."""

    def __init__(self) -> None:
        self.alias_map: dict[tuple[str, str], str] = {}
        self.compact_map: dict[tuple[str, str], list[str]] = defaultdict(list)
        self.entity_meta: dict[str, tuple[str, str, str | None]] = {}
        self.entity_counts: dict[str, int] = defaultdict(int)
        self.person_entities: list[tuple[str, str]] = []
        self.entity_keys: dict[str, set[str]] = defaultdict(set)
        self.lexical_by_type: dict[str, LexicalTypeIndex] = defaultdict(LexicalTypeIndex)

    @classmethod
    def load(cls, conn: psycopg.Connection) -> ResolveIndex:
        index = cls()
        entities = conn.execute(
            "SELECT id::text, entity_type, canonical_name, description "
            "FROM cmap.entity"
        ).fetchall()
        for eid, etype, name, desc in entities:
            eid_s = str(eid)
            et_s = str(etype)
            name_s = str(name)
            index.entity_meta[eid_s] = (et_s, name_s, desc)
            index.entity_counts[et_s] += 1
            if et_s == "Person":
                index.person_entities.append((eid_s, name_s))
            norm_canon = normalize_name(name_s, et_s)
            if norm_canon:
                index.entity_keys[eid_s].add(f"{norm_canon}|{et_s}")

        aliases = conn.execute(
            "SELECT entity_id::text, entity_type, normalized_name FROM cmap.entity_alias"
        ).fetchall()
        for eid, etype, norm in aliases:
            index.add_alias(str(eid), str(etype), str(norm))
        return index

    def entity_count(self, entity_type: str) -> int:
        return self.entity_counts.get(entity_type, 0)

    def add_entity(
        self,
        entity_id: str,
        entity_type: str,
        canonical_name: str,
        description: str | None,
    ) -> None:
        if entity_id in self.entity_meta:
            return
        self.entity_meta[entity_id] = (entity_type, canonical_name, description)
        self.entity_counts[entity_type] += 1
        if entity_type == "Person":
            self.person_entities.append((entity_id, canonical_name))
        norm_canon = normalize_name(canonical_name, entity_type)
        if norm_canon:
            self.entity_keys[entity_id].add(f"{norm_canon}|{entity_type}")

    def add_alias(self, entity_id: str, entity_type: str, normalized_name: str) -> None:
        if not normalized_name:
            return
        key = (entity_type, normalized_name)
        if key not in self.alias_map:
            self.alias_map[key] = entity_id
        ck = _compact(normalized_name)
        if len(ck) >= _LEXICAL_MIN_COMPACT:
            bucket = self.compact_map[(entity_type, ck)]
            if entity_id not in bucket:
                bucket.append(entity_id)
        self.entity_keys[entity_id].add(f"{normalized_name}|{entity_type}")
        self.lexical_by_type[entity_type].add(entity_id, normalized_name)

    def by_alias(self, entity_type: str, normalized_name: str) -> str | None:
        return self.alias_map.get((entity_type, normalized_name))

    def by_compact_candidates(
        self, entity_type: str, normalized_name: str
    ) -> list[str]:
        ck = _compact(normalized_name)
        if len(ck) < _LEXICAL_MIN_COMPACT:
            return []
        return list(self.compact_map.get((entity_type, ck), ()))

    def lexical_candidates(
        self,
        entity_type: str,
        normalized_name: str,
        predicate: Callable[[str, str], bool],
    ) -> list[str]:
        lex = self.lexical_by_type.get(entity_type)
        if lex is None:
            return []
        return lex.candidates(normalized_name, predicate)


def parse_halfvec_binary(buf: bytes | bytearray | memoryview) -> np.ndarray | None:
    """Decode pgvector binary ``halfvec`` wire format into a normalized float32 vector."""
    if len(buf) < 4:
        return None
    dim, _unused = struct.unpack_from(">HH", buf, 0)
    expected = 4 + dim * 2
    if dim <= 0 or len(buf) < expected:
        return None
    vec = np.frombuffer(buf, dtype=">f2", offset=4, count=dim).astype(np.float32)
    norm = float(np.linalg.norm(vec))
    if not norm:
        return None
    return vec / norm


def _parse_text_vector(raw: str) -> np.ndarray | None:
    stripped = raw.strip()
    if not stripped.startswith("[") or not stripped.endswith("]"):
        return None
    vec = np.fromstring(stripped[1:-1], sep=",", dtype=np.float32)
    if vec.size == 0:
        return None
    norm = float(np.linalg.norm(vec))
    if not norm:
        return None
    return vec / norm


def fetch_mention_vectors(
    conn: psycopg.Connection, mention_ids: list[str]
) -> dict[str, np.ndarray]:
    """Fetch stored embeddings for ``mention_ids`` in one binary query."""
    if not mention_ids:
        return {}
    out: dict[str, np.ndarray] = {}
    try:
        with conn.cursor(binary=True) as cur:
            cur.execute(
                "SELECT id::text, embedding::halfvec FROM cmap.mention "
                "WHERE id = ANY(%s::uuid[]) AND embedding IS NOT NULL",
                (mention_ids,),
            )
            for mid, buf in cur.fetchall():
                vec = parse_halfvec_binary(buf)
                if vec is not None:
                    out[str(mid)] = vec
        return out
    except psycopg.Error:
        conn.rollback()
    rows = conn.execute(
        "SELECT id::text, embedding::text FROM cmap.mention "
        "WHERE id = ANY(%s::uuid[]) AND embedding IS NOT NULL",
        (mention_ids,),
    ).fetchall()
    for mid, raw in rows:
        vec = _parse_text_vector(str(raw))
        if vec is not None:
            out[str(mid)] = vec
    return out


# Entries the binary index offers per name; exact distance then ranks them.
# On nine production names 400 held 222 of the 225 nearest, 200 held 215
# (2026-12-24).
NEAREST_POOL = 400


def nearest_entities(
    conn: psycopg.Connection, mention_id: str, entity_type: str, k: int
) -> list[tuple[str, str, Any]]:
    """The ``k`` entities of one type nearest a mention: id, name, description.

    Only a few hundred of a run's 5,000 names get this far. Loading every
    entity vector for them took 18-50 minutes, and each restart began again
    (#1920). The binary index picks the pool, as it does for questions.
    """
    with conn.transaction():
        conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        conn.execute(f"SET LOCAL hnsw.ef_search = {NEAREST_POOL}")
        rows = conn.execute(
            "WITH v AS MATERIALIZED ("
            "SELECT embedding FROM cmap.mention WHERE id = %(mention)s"
            "), pool AS MATERIALIZED ("
            "SELECT e.id, e.canonical_name, e.description, e.embedding "
            "FROM cmap.entity e WHERE e.entity_type = %(type)s AND e.embedding IS NOT NULL "
            "ORDER BY binary_quantize(e.embedding)::bit(1024) "
            "<~> binary_quantize((SELECT embedding FROM v))::bit(1024) LIMIT %(pool)s"
            ") SELECT id::text, canonical_name, description FROM pool "
            "ORDER BY embedding <=> (SELECT embedding FROM v), id LIMIT %(k)s",
            {
                "mention": mention_id,
                "type": entity_type,
                "pool": NEAREST_POOL,
                "k": k,
            },
        ).fetchall()
    return [(str(row[0]), str(row[1]), row[2]) for row in rows]
