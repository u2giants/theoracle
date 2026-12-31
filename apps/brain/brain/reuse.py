"""The stored answer about a passage serves its next copy (#3085).

A reply makes a new version of the whole conversation: new passages, mostly with
words a model has already read. When the whole question is the same, the answer about
the earlier version goes through the step's own checking and writing again. Derived rows
are never copied, so sender, dates, access and withdrawal are those of the new version.

``question`` is a fingerprint of the model and everything it was sent, kept in the
answer's payload, and only when the model that is to answer now (``llm.model_now``) gave
a whole answer. An answer without one is never reused: it cannot show who gave it or
whether it was cut off.
Message facts are asked about several passages at once. Their row, on the last of them,
names them all (``passages``) and what the answer stands on (``facts``, ``names``).
A passage changed after its answer (a password or a private line taken out) no longer
matches the fingerprint. An answer is judged with the copies it came through, back to
the fresh answer: when somebody has since removed a result from any of them, or one of
them is gone, the passage is read afresh. What happened to versions older than that
fresh answer no longer counts: the model has read the words again since.

To have one passage read again, set ``prompt_hash = 'read_again'`` on its
``cmap.extraction`` row instead of deleting the row. A source read again from POP Admin
is marked in ``read_notes`` and no answer from before that moment is used.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from brain.route_guard import _norm_model

# What an answer left behind and nobody took back, by step. A decision that a later one
# replaced was read rightly; one marked as reverted was not.
_STANDING = {
    "flat": "SELECT m.entity_type || ' ' || m.surface_name FROM cmap.mention m "
    "WHERE m.chunk_id = e.passage",
    "decision": "SELECT r.kind || ' ' || r.quote FROM cmap.decision_record r "
    "WHERE r.chunk_id = e.passage AND r.lifecycle_state <> 'reverted' "
    "AND r.retracted_at IS NULL "
    "UNION SELECT 'decision ' || p.quote FROM cmap.decision_repeat p "
    "WHERE p.chunk_id = e.passage",
    "function": "SELECT f.key FROM cmap.chunk_function cf JOIN cmap.function f "
    "ON f.id = cf.function_id WHERE cf.chunk_id = e.passage AND cf.origin = 'auto'",
    # The words of every passage asked about, then the names and facts still there. A
    # fact in an open or decided dispute, or that somebody called wrong, does not stand.
    "relations": "SELECT concat_ws('|', 'words', k.n, w.text) "
    "FROM jsonb_array_elements_text(e.payload->'passages') WITH ORDINALITY k(id, n) "
    "JOIN cmap.chunk w ON w.id = k.id::uuid "
    "UNION ALL SELECT concat_ws('|', 'name', m.entity_type, m.normalized_name, m.quote) "
    "FROM jsonb_array_elements_text(e.payload->'names') k(id) "
    "JOIN cmap.mention m ON m.id = k.id::uuid "
    "UNION ALL SELECT concat_ws('|', 'fact', f.entity_type, f.normalized_name, "
    "t.entity_type, t.normalized_name, r.rel_type, r.quote) "
    "FROM jsonb_array_elements_text(e.payload->'facts') k(id) "
    "JOIN cmap.relation r ON r.id = k.id::uuid AND r.retracted_at IS NULL "
    "JOIN cmap.mention f ON f.id = r.from_mention_id "
    "JOIN cmap.mention t ON t.id = r.to_mention_id "
    "WHERE NOT EXISTS (SELECT 1 FROM cmap.contradiction x WHERE r.id IN (x.relation_a, "
    "x.relation_b) AND (x.status = 'open' OR x.resolved_by IS NOT NULL)) "
    "AND NOT EXISTS (SELECT 1 FROM cmap.review_flag x WHERE x.item_type = 'relation' "
    "AND x.item_id = concat_ws(':', f.entity_id, t.entity_id, r.rel_type) "
    "AND x.action IS DISTINCT FROM 'confirm') "
    "AND NOT EXISTS (SELECT 1 FROM cmap.correction x WHERE x.active "
    "AND x.target_kind = 'relation' AND x.action <> 'confirm' "
    "AND x.target_key = concat_ws('|', f.normalized_name, f.entity_type, r.rel_type, "
    "t.normalized_name, t.entity_type))",
}
# Conversations with equal text share one version, stored under the first one's name. A
# link from this conversation's own version proves that it had that text; what lies behind
# it may be the other conversation's past. An open link (``decided_at`` NULL) only says
# that the other one still uses the text; proposals have other origins.
#
# Every table is reached by its index, a few rows at a time: ``OFFSET 0`` keeps the planner
# from reading all versions, sources or passages instead (13 s for six conversations). So
# the versions are tried from the newest, and the first one with an answer ends the search.
_ANSWER = (
    "SELECT e.id, e.chunk_id, e.model, e.payload FROM cmap.extraction e"
    " WHERE {0} AND e.stage = %(stage)s AND e.prompt_hash = %(prompt)s AND e.error IS NULL"
    " AND e.payload->>'question' = {1}.question"
    " AND ({2}.again IS NULL OR e.created_at > {2}.again) OFFSET 0"
)
_FIND_SQL = (
    "WITH RECURSIVE asked AS MATERIALIZED ("
    " SELECT q.chunk_id, q.text, q.question, n.source_id"
    " FROM unnest(%(chunks)s::uuid[], %(texts)s::text[], %(questions)s::text[])"
    " q(chunk_id, text, question) CROSS JOIN LATERAL (SELECT c.source_id FROM cmap.chunk c"
    " WHERE c.id = q.chunk_id AND c.text = q.text AND NOT EXISTS ("
    " SELECT 1 FROM cmap.extraction r WHERE r.chunk_id = c.id"
    " AND r.stage = %(stage)s AND r.prompt_hash = 'read_again') OFFSET 0) n"
    "), older(newer, id, next_id) AS ("
    " SELECT DISTINCT source_id, source_id, source_id FROM asked"
    " UNION SELECT o.newer, v.supersedes_source_id, o.id FROM older o CROSS JOIN LATERAL ("
    " SELECT v.supersedes_source_id FROM cmap.source_version v"
    " WHERE v.source_id = o.id AND v.origin = 'intake_update' OFFSET 0) v"
    "), known AS MATERIALIZED ("
    " SELECT o.newer, s.*, max(s.read_again) OVER (PARTITION BY o.newer) AS again,"
    " (SELECT x.external_ref FROM cmap.source x WHERE x.id = o.next_id) AS next_ref"
    " FROM older o CROSS JOIN LATERAL (SELECT s.id, s.origin, s.external_ref, s.created_at,"
    " (s.read_notes->>'read_again')::timestamptz AS read_again,"
    " s.visibility_scope = 'workspace' AND s.map_eligible"
    " AND s.retracted_at IS NULL AND s.quarantine_reason IS NULL AS open"
    " FROM cmap.source s WHERE s.id = o.id OFFSET 0) s"
    "), usable AS MATERIALIZED ("
    " SELECT DISTINCT o.newer, o.id, o.created_at, o.again FROM known n"
    " JOIN known o ON o.newer = n.newer AND o.id <> n.id"
    " WHERE n.id = n.newer AND n.open AND o.open"
    " AND o.origin = n.origin AND n.external_ref IN (o.external_ref, o.next_ref)"
    "), line(chunk_id, text, question, newer, id, passage, model, payload) AS ("
    " SELECT a.chunk_id, a.text, a.question, a.source_id, b.* FROM asked a CROSS JOIN LATERAL ("
    " SELECT e.* FROM (SELECT * FROM usable WHERE newer = a.source_id"
    " ORDER BY created_at DESC OFFSET 0) u"
    " CROSS JOIN LATERAL (SELECT d.id FROM cmap.chunk d WHERE d.source_id = u.id"
    " AND d.text = a.text ORDER BY d.ordinal OFFSET 0) d"
    f" CROSS JOIN LATERAL ({_ANSWER.format('e.chunk_id = d.id', 'a', 'u')}) e LIMIT 1) b"
    " UNION ALL"
    " SELECT l.chunk_id, l.text, l.question, l.newer, b.* FROM line l CROSS JOIN LATERAL ("
    " SELECT e.* FROM cmap.extraction p JOIN cmap.chunk d ON d.id = p.chunk_id"
    " AND d.text = l.text JOIN usable u ON u.newer = l.newer AND u.id = d.source_id"
    f" CROSS JOIN LATERAL ({_ANSWER.format('e.id = p.id', 'l', 'u')}) e"
    " WHERE p.id = (l.payload->>'reused_from')::uuid OFFSET 0) b"
    ") SELECT e.chunk_id::text, e.text, e.id::text, e.model, e.payload, ARRAY({standing})"
    " FROM line e"
)
# Nothing waits: what somebody else is changing right now is read afresh.
_LOCK_SQL = (
    "SELECT 1 FROM cmap.extraction e JOIN cmap.chunk d ON d.id = e.chunk_id"
    " JOIN cmap.source ds ON ds.id = d.source_id, cmap.chunk n"
    " JOIN cmap.source ns ON ns.id = n.source_id"
    " WHERE e.id = %s AND n.id = %s FOR SHARE OF n, ns, d, ds SKIP LOCKED"
)
_LOCK_PASSAGES_SQL = (
    "SELECT id::text, text FROM cmap.chunk WHERE id = ANY(%s::uuid[])"
    " ORDER BY id FOR SHARE SKIP LOCKED"
)


class DonorGoneError(RuntimeError):
    """The earlier answer may no longer be used; the passage is read afresh."""


@dataclass(frozen=True)
class Donor:
    """The answer of an earlier version to the very question a new passage asks."""

    text: str
    extraction_id: str
    model: str
    payload: dict[str, Any]

    @property
    def answer(self) -> Any:
        """The model's own reply; a step that stores a checked one keeps both."""
        return self.payload.get("answer", self.payload)

    def reply(self) -> dict[str, Any]:
        """What the new row keeps, so that the version after it can use it too."""
        return {
            "question": self.payload["question"],
            "answer": self.answer,
            "reused_from": self.extraction_id,
        }


class Reply(dict[str, Any]):
    """One parsed reply, with the model that gave it and whether it may be used again."""

    def __init__(self, reply: Mapping[str, Any], by: str, whole: bool = False) -> None:
        super().__init__(reply)
        self.by = by
        self.whole = whole


# What an answer writes, in the words of ``_STANDING``.
Results = Callable[[Donor], set[str]]


def question(model: str, sent: Any) -> str:
    """The fingerprint of one model question."""
    return hashlib.sha256(json.dumps([model, sent], ensure_ascii=False).encode()).hexdigest()


def _same_model(one: str, other: str) -> bool:
    """Whether two names mean one model; OpenRouter calls Meta's own models ``meta/...``."""
    return _norm_model(one).removeprefix("meta/") == _norm_model(other).removeprefix("meta/")


def answered_by(body: dict[str, Any], seat: str) -> str:
    """The model that gave this chat reply: ``seat`` under its own name, or its stand-in."""
    model = str(body.get("model") or seat)
    return seat if _same_model(model, seat) else model


def is_whole(body: dict[str, Any], seat: str, now: str) -> bool:
    """Whether ``now`` gave this reply to a call for ``seat``, and finished it."""
    choices = body.get("choices") or [{}]
    return choices[0].get("finish_reason") in ("stop", "end_turn") and _same_model(
        answered_by(body, seat), now
    )


def find(
    conn: Any,
    stage: str,
    prompt_hash: str,
    model: str,
    asked: Mapping[str, tuple[str, str]],
    results: Results,
) -> dict[str, Donor]:
    """The newest usable answer of ``model`` for each passage in ``asked``.

    ``asked`` gives each passage id its text and its question.
    """
    if not asked:
        return {}
    lines: dict[str, dict[str, tuple[Donor, set[str]]]] = {}
    for chunk_id, *answer, standing in conn.execute(
        _FIND_SQL.replace("{standing}", _STANDING[stage]),
        {
            "chunks": list(asked),
            "texts": [text for text, _ in asked.values()],
            "questions": [asks for _, asks in asked.values()],
            "stage": stage,
            "prompt": prompt_hash,
        },
    ).fetchall():
        donor = Donor(*answer)
        lines.setdefault(chunk_id, {})[donor.extraction_id] = donor, set(standing)
    found = {}
    for chunk_id, line in lines.items():
        copied = {donor.payload.get("reused_from") for donor, _ in line.values()}
        [newest] = [donor for donor, _ in line.values() if donor.extraction_id not in copied]
        # Every copy back to the fresh answer is there, and nothing was taken from any.
        if (
            copied <= {None, *line}
            and _same_model(newest.model, model)
            and all(results(newest) <= left for _, left in line.values())
        ):
            found[chunk_id] = newest
    return found


def confirm(
    conn: Any,
    stage: str,
    prompt_hash: str,
    chunk_id: str,
    donor: Donor,
    results: Results,
    passages: Mapping[str, str] | None = None,
) -> None:
    """Lock the answer's passage and check everything once more, last before the commit.

    Last, and without waiting, so that it can never block a withdrawal in a circle.
    Both passages must still hold the words the results were made from; so must all
    ``passages`` (id -> text) of a question about several.
    """
    if passages:
        ids = {*passages, *donor.payload["passages"]}
        words = dict(conn.execute(_LOCK_PASSAGES_SQL, (list(ids),)).fetchall())
        if words.keys() != ids or any(words[i] != text for i, text in passages.items()):
            raise DonorGoneError(chunk_id)
    held = conn.execute(_LOCK_SQL, (donor.extraction_id, chunk_id)).fetchone()
    asked = {chunk_id: (donor.text, str(donor.payload["question"]))}
    if (
        held is None
        or find(conn, stage, prompt_hash, donor.model, asked, results).get(chunk_id) != donor
    ):
        raise DonorGoneError(chunk_id)


def words_now(conn: Any, chunk_id: str) -> str:
    """The passage as it stands, once whoever is changing it is done.

    The words at hand may just have lost a password, so they are not asked about again.
    """
    row = conn.execute(
        "SELECT text FROM cmap.chunk WHERE id = %s FOR SHARE", (chunk_id,)
    ).fetchone()
    if row is None:
        raise LookupError(f"passage {chunk_id} is gone")
    return row[0]
