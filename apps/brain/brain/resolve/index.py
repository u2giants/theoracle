"""In-memory alias, lexical, and entity-vector indexes for fast entity linking (#768)."""

from __future__ import annotations

import logging
import struct
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import numpy as np
import psycopg

from brain.config import ENTITY_VECTOR_DIR, Settings, get_settings
from brain.db import get_pool
from brain.extract.normalize import normalize_name
from brain.questions import pause_job_thread
from brain.resolve.vector_files import MAX_PARTS, PART_ROWS, VectorFiles
from brain.seats import stage_model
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
        # (type, described_at_count): a name's vector changes only when it is
        # described. Recounts and renames must not reload it (#1920).
        self.entity_vector_version: dict[str, tuple[str, Any]] = {}
        self.entity_counts: dict[str, int] = defaultdict(int)
        self.person_entities: list[tuple[str, str]] = []
        self.entity_keys: dict[str, set[str]] = defaultdict(set)
        self.item_codes: frozenset[str] = frozenset()  # see ``item_code``
        self.lexical_by_type: dict[str, LexicalTypeIndex] = defaultdict(LexicalTypeIndex)

    @classmethod
    def load(cls, conn: psycopg.Connection) -> ResolveIndex:
        index = cls()
        entities = conn.execute(
            "SELECT id::text, entity_type, canonical_name, description, described_at_count "
            "FROM cmap.entity"
        ).fetchall()
        for eid, etype, name, desc, described_at_count in entities:
            eid_s = str(eid)
            et_s = str(etype)
            name_s = str(name)
            index.entity_meta[eid_s] = (et_s, name_s, desc)
            index.entity_vector_version[eid_s] = (et_s, described_at_count)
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


class EntityVectorCache:
    """Process-wide normalized float16 matrix of entity embeddings per ``entity_type``."""

    def __init__(self, files: VectorFiles | None = None) -> None:
        self.files = files
        self._files_read = False
        self._lock = threading.Lock()
        # One load at a time. Take it before a database connection, so that a
        # waiting job holds none (#1921).
        self.load_lock = threading.RLock()
        self._by_id: dict[str, tuple[str, Any, np.ndarray | None]] = {}
        self._type_dirty: set[str] = set()
        self._type_matrices: dict[str, tuple[list[str], np.ndarray]] = {}

    def _read_files(self, live_entities: dict[str, tuple[str, Any]]) -> None:
        """Once per process: take what an earlier process saved."""
        files = self.files
        if files is None or self._files_read:
            return
        self._files_read = True
        with self._lock:
            newer = set(self._by_id)  # added by this process already
        rows = 0
        for entries in files.load():
            pause_job_thread()
            rows += len(entries)
            with self._lock:
                for eid, etype, version, vec in entries:
                    if eid in live_entities and eid not in newer:
                        self._by_id[eid] = (etype, version, vec)
                        self._type_dirty.add(etype)
        with self._lock:
            kept = [(e, t, v, vec) for e, (t, v, vec) in self._by_id.items() if vec is not None]
        logger.info("entity vectors: %d kept of %d saved", len(kept), rows)
        if rows > 2 * len(kept) or files.part_count() > MAX_PARTS:
            with _VECTOR_CACHE_LOCK:
                if self.files is files:  # a re-embed may have retired this load
                    files.rewrite(kept)

    def _save(
        self, entries: list[tuple[str, str, Any, np.ndarray]], *, update: bool = False
    ) -> None:
        with _VECTOR_CACHE_LOCK:
            files = self.files
            if files is not None and not files.save(entries) and update:
                # An older part can have the same description count. A restart
                # cannot distinguish it from the update we failed to save.
                files.clear()

    def sync(
        self, conn: psycopg.Connection, live_entities: dict[str, tuple[str, Any]]
    ) -> None:
        """Incrementally drop deleted entities and fetch new or re-described embeddings.

        For name linking: it drops every name not listed.
        """
        with self.load_lock:
            self._read_files(live_entities)
            with self._lock:
                stale = [eid for eid in self._by_id if eid not in live_entities]
                for eid in stale:
                    etype, _, _ = self._by_id.pop(eid)
                    self._type_dirty.add(etype)
            self._load(conn, live_entities)

    def _load(
        self,
        conn: psycopg.Connection,
        live_entities: dict[str, tuple[str, Any]],
        *,
        retry_empty: bool = False,
        after_batch: Callable[[], None] | None = None,
    ) -> None:
        """Fetch missing or outdated vectors; never drops. Holds ``load_lock``.

        Every batch is kept as it arrives, in memory and on disk, so a stopped
        or failed load goes on from there.
        """
        with self._lock:
            to_fetch = [
                eid
                for eid, (etype, version) in live_entities.items()
                if eid not in self._by_id
                or self._by_id[eid][0] != etype
                or self._by_id[eid][1] != version
                or (retry_empty and self._by_id[eid][2] is None)
            ]

        if not to_fetch:
            return

        started = time.monotonic()
        use_halfvec = True
        for start in range(0, len(to_fetch), PART_ROWS):
            # A full load is 75 chunks; let a question in flight go first.
            pause_job_thread()
            batch = to_fetch[start : start + PART_ROWS]
            fetched: dict[str, np.ndarray] = {}
            if use_halfvec:
                try:
                    with conn.cursor(binary=True) as cur:
                        cur.execute(
                            "SELECT id::text, embedding::halfvec FROM cmap.entity "
                            "WHERE id = ANY(%s::uuid[]) AND embedding IS NOT NULL",
                            (batch,),
                        )
                        for eid, buf in cur.fetchall():
                            vec = parse_halfvec_binary(buf)
                            if vec is not None:
                                fetched[str(eid)] = vec.astype(np.float16)
                except psycopg.Error:
                    conn.rollback()
                    use_halfvec = False
            if not use_halfvec:
                rows = conn.execute(
                    "SELECT id::text, embedding::text FROM cmap.entity "
                    "WHERE id = ANY(%s::uuid[]) AND embedding IS NOT NULL",
                    (batch,),
                ).fetchall()
                for eid, raw in rows:
                    vec = _parse_text_vector(str(raw))
                    if vec is not None:
                        fetched[str(eid)] = vec.astype(np.float16)

            with self._lock:
                for eid in batch:
                    etype, version = live_entities[eid]
                    old = self._by_id.get(eid)
                    if old is not None and old[0] != etype:
                        self._type_dirty.add(old[0])
                    self._by_id[eid] = (etype, version, fetched.get(eid))
                    self._type_dirty.add(etype)
            # A name without a vector is not saved: it may get one later
            # without a new version.
            self._save([(eid, *live_entities[eid], vec) for eid, vec in fetched.items()])
            if after_batch is not None:
                after_batch()
        logger.info(
            "entity vectors: %d of %d loaded from the database in %.0f s; %d parts on disk",
            len(to_fetch),
            len(live_entities),
            time.monotonic() - started,
            files.part_count() if (files := self.files) is not None else 0,
        )

    def add_vectors(
        self, entries: Iterable[tuple[str, str, Any, np.ndarray]]
    ) -> None:
        added = [(eid, etype, version, vec.astype(np.float16)) for eid, etype, version, vec in entries]
        with self._lock:
            for eid, etype, version, vec in added:
                self._by_id[eid] = (etype, version, vec)
                self._type_dirty.add(etype)
        self._save(added, update=True)

    def load_all(self, settings: Settings | None = None) -> dict[str, np.ndarray]:
        """Every stored name vector by entity id, as held here (float16) (#1921).

        Report grouping uses the same ones, so they are not read a second time.
        The arrays are shared: never change one in place. Drops nothing, so a
        name that linking adds meanwhile stays. Uses its own connection.
        """
        with self.load_lock, get_pool(settings).connection() as conn:
            live = {
                str(eid): (str(etype), version)
                for eid, etype, version in conn.execute(
                    "SELECT id::text, entity_type, described_at_count FROM cmap.entity"
                ).fetchall()
            }
            conn.commit()
            # Every name: what is saved on disk and not listed is thrown away.
            self._read_files(live)
            # One without a vector may have got it since, without a new version.
            self._load(conn, live, retry_empty=True, after_batch=conn.commit)
            with self._lock:
                return {
                    eid: vec
                    for eid, (_type, _version, vec) in self._by_id.items()
                    if vec is not None
                }

    def _matrix_for(self, entity_type: str) -> tuple[list[str], np.ndarray] | None:
        with self._lock:
            if entity_type not in self._type_dirty and entity_type in self._type_matrices:
                return self._type_matrices[entity_type]
            items = [
                (eid, entry[2])
                for eid, entry in self._by_id.items()
                if entry[0] == entity_type and entry[2] is not None
            ]
            self._type_dirty.discard(entity_type)
            if not items:
                self._type_matrices.pop(entity_type, None)
                return None
            ids = [eid for eid, _ in items]
            mat = np.stack([vec for _, vec in items], axis=0).astype(np.float32)
            self._type_matrices[entity_type] = (ids, mat)
            return ids, mat

    def shortlist_batch(
        self, entity_type: str, mention_vecs: np.ndarray, k: int
    ) -> list[list[str]]:
        """Return top-``k`` entity IDs per row in ``mention_vecs`` by cosine."""
        if mention_vecs.size == 0:
            return []
        pair = self._matrix_for(entity_type)
        if pair is None:
            return [[] for _ in range(mention_vecs.shape[0])]
        ids, mat = pair
        scores = mention_vecs @ mat.T
        n_entities = len(ids)
        take = min(k, n_entities)
        out: list[list[str]] = []
        if take == n_entities:
            for row in scores:
                order = np.argsort(-row, kind="stable")
                out.append([ids[i] for i in order])
            return out
        top_idx = np.argpartition(-scores, kth=take - 1, axis=1)[:, :take]
        for row_idx, idxs in enumerate(top_idx):
            row_scores = scores[row_idx, idxs]
            order = np.argsort(-row_scores, kind="stable")
            out.append([ids[int(idxs[j])] for j in order])
        return out


_VECTOR_CACHES: dict[str, EntityVectorCache] = {}
_VECTOR_CACHE_LOCK = threading.Lock()


def _vector_files(cfg: Settings) -> VectorFiles | None:
    root = Path(cfg.brain_import_dir)
    if not root.is_dir():
        return None
    model = stage_model(cfg, "embed") or ""
    return VectorFiles(root / ENTITY_VECTOR_DIR, model, cfg.brain_embed_dims)


def drop_entity_vector_caches() -> None:
    """A re-embed rewrites vectors without changing their version."""
    with _VECTOR_CACHE_LOCK:
        for cache in _VECTOR_CACHES.values():
            cache.files = None  # a run still using it must not save old vectors
        _VECTOR_CACHES.clear()
        files = _vector_files(get_settings())
        if files is not None:
            files.clear()


def get_entity_vector_cache(settings: Settings | None = None) -> EntityVectorCache:
    """Process-wide entity embedding cache keyed by configured database URL."""
    cfg = settings if settings is not None else get_settings()
    key = cfg.database_url or ""
    with _VECTOR_CACHE_LOCK:
        cache = _VECTOR_CACHES.get(key)
        if cache is None:
            cache = EntityVectorCache(_vector_files(cfg))
            _VECTOR_CACHES[key] = cache
        return cache
