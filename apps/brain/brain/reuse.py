"""The stored answer about a passage serves its next copy (#3085).

A reply makes a new version of the whole conversation: new passages, mostly with
words a model has already read. For the steps whose question holds nothing but the
passage and the instruction, the answer about the earlier version goes through the
step's own checking and writing again. Derived rows are never copied, so sender,
dates, access and withdrawal are those of the new version.

``question`` is a fingerprint of the model and everything it was sent, kept in the
answer's payload, and only when the seat's own model gave a whole answer. An answer
without one is never reused: it cannot show who gave it or whether it was cut off.
A passage changed after its answer (a password or a private line taken out) no longer
matches the fingerprint. An answer whose results somebody has since removed is not
reused, nor is an older copy of it.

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

_OPEN = (
    "{0}.visibility_scope = 'workspace' AND {0}.map_eligible "
    "AND {0}.retracted_at IS NULL AND {0}.quarantine_reason IS NULL"
)
# What an answer left behind and still stands, by step.
_STANDING = {
    "flat": "SELECT m.entity_type || ' ' || m.surface_name FROM cmap.mention m "
    "WHERE m.chunk_id = d.id",
    "decision": "SELECT r.quote FROM cmap.decision_record r WHERE r.chunk_id = d.id "
    "AND r.lifecycle_state = 'active' AND r.retracted_at IS NULL "
    "UNION SELECT p.quote FROM cmap.decision_repeat p WHERE p.chunk_id = d.id",
    "function": "SELECT f.key FROM cmap.chunk_function cf JOIN cmap.function f "
    "ON f.id = cf.function_id WHERE cf.chunk_id = d.id AND cf.origin = 'auto'",
}
_FIND_SQL = (
    "WITH RECURSIVE asked AS MATERIALIZED ("
    " SELECT q.chunk_id, q.text, q.question, c.source_id"
    " FROM unnest(%(chunks)s::uuid[], %(texts)s::text[], %(questions)s::text[])"
    " q(chunk_id, text, question)"
    " JOIN cmap.chunk c ON c.id = q.chunk_id"
    "), older(newer, id) AS ("
    " SELECT DISTINCT source_id, source_id FROM asked"
    " UNION SELECT o.newer, v.supersedes_source_id FROM older o"
    " JOIN cmap.source_version v ON v.source_id = o.id"
    " AND v.origin = 'intake_update' AND v.decided_at IS NOT NULL"
    ") SELECT n.id::text, a.text, e.id::text, e.model, e.payload, ARRAY({standing})"
    " FROM asked a JOIN cmap.chunk n ON n.id = a.chunk_id AND n.text = a.text"
    " JOIN cmap.source ns ON ns.id = n.source_id"
    " JOIN older o ON o.newer = ns.id AND o.id <> ns.id"
    " JOIN cmap.source ds ON ds.id = o.id"
    " AND ds.origin = ns.origin AND ds.external_ref = ns.external_ref"
    " JOIN cmap.chunk d ON d.source_id = ds.id AND d.text = a.text"
    " JOIN cmap.extraction e ON e.chunk_id = d.id AND e.stage = %(stage)s"
    " AND e.prompt_hash = %(prompt)s AND e.error IS NULL"
    " AND e.payload->>'question' = a.question"
    f" WHERE {_OPEN.format('ns')} AND {_OPEN.format('ds')}"
    " AND NOT EXISTS (SELECT 1 FROM older x JOIN cmap.source xs ON xs.id = x.id"
    " WHERE x.newer = ns.id AND (xs.read_notes->>'read_again')::timestamptz >= e.created_at)"
    " AND NOT EXISTS (SELECT 1 FROM cmap.extraction r WHERE r.chunk_id = n.id"
    " AND r.stage = %(stage)s AND r.prompt_hash = 'read_again')"
    " ORDER BY ds.created_at DESC, d.ordinal"
)
# Nothing waits: what somebody else is changing right now is read afresh.
_LOCK_SQL = " FOR SHARE OF n, ns, ds, d, e SKIP LOCKED"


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


# What an answer writes, in the words of ``_STANDING``.
Results = Callable[[Donor], set[str]]


def question(model: str, sent: Any) -> str:
    """The fingerprint of one model question."""
    return hashlib.sha256(json.dumps([model, sent], ensure_ascii=False).encode()).hexdigest()


def is_whole(body: dict[str, Any], model: str) -> bool:
    """Whether the seat's own model gave this chat reply and finished it."""
    choices = body.get("choices") or [{}]
    return choices[0].get("finish_reason") in ("stop", "end_turn") and _norm_model(
        str(body.get("model") or model)
    ) == _norm_model(model)


def find(
    conn: Any,
    stage: str,
    prompt_hash: str,
    asked: Mapping[str, tuple[str, str]],
    results: Results,
    *,
    lock: bool = False,
) -> dict[str, Donor]:
    """The newest usable answer for each passage id in ``asked`` (id -> text, question)."""
    if not asked:
        return {}
    rows = conn.execute(
        _FIND_SQL.replace("{standing}", _STANDING[stage]) + (_LOCK_SQL if lock else ""),
        {
            "chunks": list(asked),
            "texts": [text for text, _ in asked.values()],
            "questions": [asks for _, asks in asked.values()],
            "stage": stage,
            "prompt": prompt_hash,
        },
    ).fetchall()
    found: dict[str, Donor] = {}
    corrected: set[str] = set()
    for chunk_id, *answer, standing in rows:
        donor = Donor(*answer)
        if not results(donor) <= set(standing):
            corrected.add(chunk_id)
        found.setdefault(chunk_id, donor)
    return {chunk_id: donor for chunk_id, donor in found.items() if chunk_id not in corrected}


def confirm(
    conn: Any, stage: str, prompt_hash: str, chunk_id: str, donor: Donor, results: Results
) -> None:
    """Lock the answer and check it once more, as the last step before the commit.

    Last, and without waiting, so that it can never block a withdrawal in a circle.
    Both passages must still hold the words the results were made from.
    """
    asked = {chunk_id: (donor.text, str(donor.payload["question"]))}
    if find(conn, stage, prompt_hash, asked, results, lock=True).get(chunk_id) != donor:
        raise DonorGoneError(chunk_id)
