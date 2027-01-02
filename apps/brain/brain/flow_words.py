"""What a process keeps of a document that closes (#2263).

A process is shown to everyone. Each step's words are those of the source behind
its first evidence, and the title, trigger and outcome those of the flow's first
source; ``process_pass._write_flow`` keeps both true. So:

- deleted, refused, restricted or erased: the words go at once;
- replaced by a copy everyone may read: they stay, and the flow names that copy;
- a conversation that lost one message or was merged: a step stays while another
  live message still says its quote, and moves to the rebuilt conversation
  (``follow_rebuilt_conversations``) once that is read.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from brain.db import get_pool
from brain.intake.retract import SHARED_SOURCE_SQL
from brain.visibility import source_visible_sql

logger = logging.getLogger(__name__)

# A shorter quote can turn up in a message that says something else.
MIN_QUOTE = 20
# Steps one pass moves to rebuilt conversations; the rest wait for the next.
REPOINT_LIMIT = 500


def still_shared(conn: Any, source_id: str) -> bool:
    """Whether everyone may still read this source; locks it until the commit.

    A flow is shown to everyone, so only such a source is written into one. The
    lock makes a withdrawal wait, and then find what was written.
    """
    vis_sql, params = source_visible_sql("s", unchecked_files=True)
    return (
        conn.execute(
            f"SELECT 1 FROM cmap.source s WHERE s.id = %s AND {vis_sql} "
            "FOR NO KEY UPDATE",
            (source_id, *params),
        ).fetchone()
        is not None
    )


def replaced_copies(conn: Any, source_ids: Sequence[str]) -> list[str]:
    """The older copies that gave way to these sources (#1921).

    Read it before ``forget_replacements``: their words rest on the newest copy.
    """
    return [
        r[0]
        for r in conn.execute(
            "SELECT id::text FROM cmap.source WHERE replaced_by IS NOT NULL "
            "AND replaced_by = ANY(%s::uuid[])",
            (list(source_ids),),
        ).fetchall()
    ]


def follow_flow_sources(conn: Any, replaced_by: Mapping[str, str]) -> None:
    """A flow names the copy that took a source's place; its words stay."""
    for old, new in replaced_by.items():
        conn.execute(
            "UPDATE cmap.process_flow f SET sources = ARRAY("
            "  SELECT x FROM (SELECT CASE WHEN u.x = %(old)s::uuid THEN %(new)s::uuid "
            "    ELSE u.x END AS x, u.n FROM unnest(f.sources) WITH ORDINALITY u(x, n)) y "
            "  GROUP BY x ORDER BY min(n)) "
            "WHERE %(old)s::uuid = ANY(f.sources)",
            {"old": old, "new": new},
        )


_EVIDENCE = (
    "SELECT e.id, e.quote, c.source_id FROM cmap.chunk c "
    "JOIN cmap.{table} e ON e.chunk_id = c.id WHERE c.source_id = ANY(%(ids)s::uuid[])"
)


def _still_said(
    conn: Any, source_ids: list[str], threads: Sequence[tuple[str, str]]
) -> list[str]:
    """The evidence of these sources that a live message of these threads still says."""
    if not threads:
        return []
    from brain.extract.relations import find_quote  # noqa: PLC0415

    live = [
        (str(n), row[0])
        for n, row in enumerate(
            conn.execute(
                "SELECT i.body_text FROM unnest(%s::text[], %s::text[]) t(origin, thread_key) "
                "JOIN cmap.intake_item i ON i.origin = t.origin AND i.thread_key = t.thread_key "
                "WHERE i.retracted_at IS NULL AND i.drop_reason IS NULL AND i.body_text <> ''",
                ([t[0] for t in threads], [t[1] for t in threads]),
            ).fetchall()
        )
    ]
    if not live:
        return []
    used = conn.execute(
        "WITH said AS MATERIALIZED ("
        + _EVIDENCE.format(table="relation")
        + " UNION ALL "
        + _EVIDENCE.format(table="mention")
        + ") SELECT DISTINCT said.id::text, said.quote FROM cmap.flow_step s "
        "CROSS JOIN LATERAL unnest(s.evidence_relation_ids) e(id) JOIN said ON said.id = e.id",
        {"ids": source_ids},
    ).fetchall()
    return [
        eid
        for eid, quote in used
        if len(quote.strip()) >= MIN_QUOTE and any(find_quote([part], quote) for part in live)
    ]


def forget_flow_words(
    conn: Any,
    source_ids: Sequence[str],
    threads: Sequence[tuple[str, str]] = (),
    *,
    keep_process_id: str | None = None,
) -> int:
    """Take what these sources wrote out of every process flow (#2263).

    On reassignment leave the destination process untouched.
    A step stays only while another source backs it, or while a live message of
    ``threads`` (origin, thread key) still says its quote. The source that then
    stands first is read again to describe it. Returns the flows that lost
    words; the caller commits.
    """
    ids = [str(s) for s in source_ids]
    if not ids:
        return 0
    flows = conn.execute(
        # Also by evidence: a kept step's source has already left ``sources``.
        "WITH said AS MATERIALIZED (" + _EVIDENCE.format(table="relation")
        + " UNION ALL " + _EVIDENCE.format(table="mention")
        + "), backed AS MATERIALIZED (SELECT DISTINCT s.flow_id FROM cmap.flow_step s "
        "  CROSS JOIN LATERAL unnest(s.evidence_relation_ids) e(id) JOIN said ON said.id = e.id), "
        "hit AS (SELECT id, COALESCE(sources[1] = ANY(%(ids)s::uuid[]), false) AS named "
        "  FROM cmap.process_flow WHERE process_entity_id IS DISTINCT FROM %(keep)s::uuid "
        "  AND (sources && %(ids)s::uuid[] "
        "  OR id IN (SELECT flow_id FROM backed)) FOR UPDATE) "
        "UPDATE cmap.process_flow f SET sources = ARRAY("
        "  SELECT u.x FROM unnest(f.sources) WITH ORDINALITY u(x, n) "
        "  WHERE u.x <> ALL(%(ids)s::uuid[]) ORDER BY u.n) "
        "FROM hit WHERE f.id = hit.id "
        "RETURNING f.id::text, hit.named, f.sources[1]::text",
        {"ids": ids, "keep": keep_process_id},
    ).fetchall()
    if not flows:
        return 0
    still_said = _still_said(conn, ids, threads)
    changed, evidence = _drop_words(
        conn, ids, [f[0] for f in flows], [f[0] for f in flows if f[1]], still_said
    )
    # A flow no source and no live message backs any more is forgotten too.
    conn.execute(
        "DELETE FROM cmap.process_flow f WHERE f.id = ANY(%s::uuid[]) AND f.sources = '{}' "
        "AND NOT EXISTS (SELECT 1 FROM cmap.flow_step s WHERE s.flow_id = f.id "
        "AND s.evidence_relation_ids && %s::uuid[])",
        ([f[0] for f in flows], still_said),
    )
    # Read again: what now stands first, and these sources if they come back.
    conn.execute(
        "UPDATE cmap.source SET read_notes = read_notes - 'process_pass' "
        "WHERE read_notes ? 'process_pass' AND (id = ANY(%(first)s::uuid[]) OR id IN ("
        "  SELECT c.source_id FROM cmap.chunk c WHERE c.id IN ("
        "    SELECT chunk_id FROM cmap.relation WHERE id = ANY(%(evidence)s::uuid[]) "
        "    UNION SELECT chunk_id FROM cmap.mention WHERE id = ANY(%(evidence)s::uuid[]))))",
        {"first": [*ids, *(f[2] for f in flows if f[1] and f[2])], "evidence": evidence},
    )
    return changed


def _drop_words(
    conn: Any,
    source_ids: list[str],
    flow_ids: list[str],
    named: list[str],
    still_said: list[str],
) -> tuple[int, list[str]]:
    """Drop these sources' evidence from these flows, and the words behind it.

    ``still_said`` lists evidence that stays: a live message still says it.
    ``named`` flows also lose their title, trigger and outcome. The summarised
    steps mix every step, so a flow that lost words is summarised again. Returns
    the number of those flows and the evidence to read again for missing words or people.
    """
    # The first citation owns the performer. Other observed people were merged
    # across sources, so retain only those still cited and reread contributors
    # for performers inferred from context rather than named in a citation.
    pruned = conn.execute(
        """
        WITH gone AS MATERIALIZED (
            SELECT r.id FROM cmap.chunk c JOIN cmap.relation r ON r.chunk_id = c.id
            WHERE c.source_id = ANY(%s::uuid[])
            UNION ALL
            SELECT m.id FROM cmap.chunk c JOIN cmap.mention m ON m.chunk_id = c.id
            WHERE c.source_id = ANY(%s::uuid[])
            EXCEPT ALL SELECT unnest(%s::uuid[])
        ), step AS (
            SELECT s.id AS step_id, s.observed_person_entity_ids AS people,
                s.performer_role_entity_id AS role_id,
                bool_or(gone.id IS NOT NULL AND u.n = 1) AS own,
                COALESCE(array_agg(u.evidence ORDER BY u.n)
                         FILTER (WHERE gone.id IS NULL), '{}') AS rest
            FROM cmap.flow_step s CROSS JOIN LATERAL
                unnest(s.evidence_relation_ids) WITH ORDINALITY u(evidence, n)
            LEFT JOIN gone ON gone.id = u.evidence
            WHERE s.flow_id = ANY(%s::uuid[])
            GROUP BY s.id HAVING bool_or(gone.id IS NOT NULL)
        )
        UPDATE cmap.flow_step s SET evidence_relation_ids = step.rest,
            observed_person_entity_ids = ARRAY(
                SELECT person FROM unnest(step.people) WITH ORDINALITY p(person, n)
                WHERE (NOT step.own AND person = s.performer_entity_id)
                   OR person IN (
                       SELECT m.entity_id FROM cmap.mention m WHERE m.id = ANY(step.rest)
                       UNION ALL
                       SELECT m.entity_id FROM cmap.relation r
                       JOIN cmap.mention m ON m.id = r.from_mention_id
                       WHERE r.id = ANY(step.rest) AND r.rel_type = 'PERFORMS'
                   )
                ORDER BY n
            ),
            input = CASE WHEN step.own THEN NULL ELSE s.input END,
            output = CASE WHEN step.own THEN NULL ELSE s.output END,
            decision = CASE WHEN step.own THEN NULL ELSE s.decision END,
            typical_duration = CASE WHEN step.own THEN NULL ELSE s.typical_duration END,
            performer_entity_id = CASE WHEN step.own THEN NULL ELSE s.performer_entity_id END,
            performer_role_entity_id = CASE WHEN NOT step.own THEN (
                SELECT CASE WHEN e.entity_type = 'Role' THEN e.id ELSE prm.role_entity_id END
                FROM cmap.entity e LEFT JOIN cmap.person_role_map prm ON prm.person_entity_id = e.id
                WHERE e.id = s.performer_entity_id
            ) END,
            system_entity_id = CASE WHEN step.own THEN NULL ELSE s.system_entity_id END
        FROM step WHERE s.id = step.step_id
        RETURNING s.flow_id::text, step.own, step.rest::text[],
                  step.people IS DISTINCT FROM s.observed_person_entity_ids
                  OR step.role_id IS DISTINCT FROM s.performer_role_entity_id
        """,
        (source_ids, source_ids, still_said, flow_ids),
    ).fetchall()
    conn.execute(
        "DELETE FROM cmap.flow_step WHERE flow_id = ANY(%s::uuid[]) "
        "AND evidence_relation_ids = '{}'",
        (flow_ids,),
    )
    conn.execute(
        "UPDATE cmap.flow_step s SET branch_of = NULL "
        "WHERE s.flow_id = ANY(%s::uuid[]) AND s.branch_of IS NOT NULL AND NOT EXISTS ("
        "SELECT 1 FROM cmap.flow_step b WHERE b.flow_id = s.flow_id AND b.ordinal = s.branch_of)",
        (flow_ids,),
    )
    conn.execute(
        "UPDATE cmap.process_flow f SET trigger = NULL, outcome = NULL, "
        # Its own name only while another open document has it (#2263).
        "title = CASE WHEN EXISTS (SELECT 1 FROM cmap.mention m "
        "  JOIN cmap.chunk c ON c.id = m.chunk_id JOIN cmap.source s ON s.id = c.source_id "
        f"  WHERE m.entity_id = e.id AND s.id <> ALL(%s::uuid[]) AND {SHARED_SOURCE_SQL}) "
        "OR NOT EXISTS (SELECT 1 FROM cmap.mention m WHERE m.entity_id = e.id) "
        "THEN e.canonical_name ELSE '(name not shown)' END "
        "FROM cmap.entity e WHERE e.id = f.process_entity_id AND f.id = ANY(%s::uuid[])",
        (source_ids, named),
    )
    changed = sorted({*named, *(row[0] for row in pruned if row[1] or row[3])})
    conn.execute(
        "UPDATE cmap.process_flow SET version = version + 1, scope = NULL, "
        "scope_reason = NULL, main_steps = NULL, main_trigger = NULL, main_outcome = NULL, "
        "understood_hash = NULL, understood_version = NULL, understood_at = NULL "
        "WHERE id = ANY(%s::uuid[])",
        (changed,),
    )
    reread = [
        eid
        for _, own, rest, attribution_changed in pruned
        if own or attribution_changed
        for eid in (rest if attribution_changed else rest[:1])
    ]
    return len(changed), reread


def _live_conversations(
    conn: Any, refs: set[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    """The current source of each conversation, also after it was merged."""
    from brain.intake.graph_mail import exchange_conversation_key  # noqa: PLC0415

    keys = {ref: ref[1] for ref in refs}
    merged = {
        ref: ckey
        for ref in refs
        if ref[0] == "email" and (ckey := exchange_conversation_key(ref[1]))
    }
    winners = dict(
        conn.execute(
            "SELECT conversation_key, thread_key FROM cmap.email_conversation_alias "
            "WHERE conversation_key = ANY(%s)",
            (sorted(set(merged.values())),),
        ).fetchall()
    )
    keys.update({ref: winners[ckey] for ref, ckey in merged.items() if ckey in winners})
    vis_sql, _ = source_visible_sql("s")
    found = {
        (r[0], r[1]): r[2]
        for r in conn.execute(
            "SELECT t.origin, t.thread_key, s.id::text "
            "FROM unnest(%s::text[], %s::text[]) k(origin, thread_key) "
            "JOIN cmap.intake_thread t ON t.origin = k.origin AND t.thread_key = k.thread_key "
            f"JOIN cmap.source s ON s.id = t.source_id AND {vis_sql} "
            "WHERE t.verdict = 'kept' AND s.read_state = 'read'",
            ([ref[0] for ref in keys], list(keys.values())),
        ).fetchall()
    }
    return {
        ref: found[(ref[0], key)] for ref, key in keys.items() if (ref[0], key) in found
    }


def follow_rebuilt_conversations(
    limit: int = REPOINT_LIMIT, *, source_ids: list[str] | None = None
) -> int:
    """Point steps at the live version of a conversation that was rebuilt.

    Only where that version still holds the step's quote, word for word; no
    model is called. Each flow is committed on its own. Returns the evidence
    moved, at most ``limit``.
    """
    from brain.extract.relations import find_quote  # noqa: PLC0415

    with get_pool().connection() as conn:
        rows = conn.execute(
            "WITH used AS MATERIALIZED (SELECT DISTINCT s.flow_id, e.id "
            "  FROM cmap.flow_step s CROSS JOIN LATERAL unnest(s.evidence_relation_ids) e(id)), "
            "said AS (SELECT u.flow_id, r.id, r.quote, r.chunk_id FROM used u "
            "  JOIN cmap.relation r ON r.id = u.id "
            "  UNION ALL SELECT u.flow_id, m.id, m.quote, m.chunk_id FROM used u "
            "  JOIN cmap.mention m ON m.id = u.id) "
            "SELECT said.flow_id::text, said.id::text, said.quote, o.origin, o.external_ref "
            "FROM said JOIN cmap.chunk c ON c.id = said.chunk_id "
            "JOIN cmap.source o ON o.id = c.source_id "
            "WHERE o.retracted_at IS NOT NULL AND (o.visibility_scope = 'workspace' "
            # Closed only because no mailbox copy was on record (#768 B1).
            "  OR o.quarantine_reason LIKE 'b1\\_no\\_mailbox\\_copy%%') "
            "AND o.origin IN ('email', 'teams_chat') AND o.external_ref IS NOT NULL "
            "AND (%(ids)s::uuid[] IS NULL OR o.id = ANY(%(ids)s::uuid[])) "
            "ORDER BY 1, 2",
            {"ids": source_ids},
        ).fetchall()
        live = _live_conversations(conn, {(r[3], r[4]) for r in rows})
        conn.commit()
    flows: dict[str, dict[str, list[tuple[str, str]]]] = {}
    for flow_id, evidence, quote, origin, ref in rows:
        target = live.get((origin, ref))
        if target and len(quote.strip()) >= MIN_QUOTE:
            flows.setdefault(flow_id, {}).setdefault(target, []).append((evidence, quote))
    moved = 0
    for flow_id, targets in flows.items():
        if moved >= limit:
            break
        with get_pool().connection() as conn:
            for target, evidence in sorted(targets.items()):
                if not still_shared(conn, target):
                    continue
                window = conn.execute(
                    "SELECT id::text, text FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
                    (target,),
                ).fetchall()
                swap = {}
                for old, quote in evidence:
                    if moved + len(swap) >= limit:
                        break
                    chunk_id = find_quote(window, quote)
                    if chunk_id and (new := _same_evidence(conn, old, chunk_id)):
                        swap[old] = new
                if swap:
                    _swap_evidence(conn, flow_id, target, swap)
                    moved += len(swap)
            conn.commit()
    if moved:
        logger.info("process steps moved to rebuilt conversations: %d", moved)
    return moved


# No join: with one it read every mention for each piece of evidence, 70 s (#520).
_COPY_MENTION = (
    "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
    "quote, entity_id) SELECT %(chunk)s, m.entity_type, m.surface_name, "
    "m.normalized_name, COALESCE((SELECT quote FROM cmap.relation WHERE id = %(old)s), "
    "m.quote), m.entity_id FROM cmap.mention m "
    "WHERE m.id = COALESCE((SELECT from_mention_id FROM cmap.relation "
    "WHERE id = %(old)s), %(old)s::uuid) AND m.entity_id IS NOT NULL "
    "RETURNING id::text"
)


def _same_evidence(conn: Any, evidence_id: str, chunk_id: str) -> str | None:
    """The live passage's own record of this evidence, or a copy of the old mention."""
    row = conn.execute(
        "SELECT n.id::text FROM cmap.relation o "
        "JOIN cmap.mention oa ON oa.id = o.from_mention_id "
        "JOIN cmap.mention ob ON ob.id = o.to_mention_id "
        "JOIN cmap.relation n ON n.chunk_id = %(chunk)s AND n.rel_type = o.rel_type "
        "  AND n.quote = o.quote "
        "JOIN cmap.mention na ON na.id = n.from_mention_id AND na.entity_id = oa.entity_id "
        "JOIN cmap.mention nb ON nb.id = n.to_mention_id AND nb.entity_id = ob.entity_id "
        "WHERE o.id = %(old)s "
        "UNION ALL SELECT n.id::text FROM cmap.mention o "
        "JOIN cmap.mention n ON n.chunk_id = %(chunk)s AND n.entity_id = o.entity_id "
        "  AND n.quote = o.quote WHERE o.id = %(old)s LIMIT 1",
        {"old": evidence_id, "chunk": chunk_id},
    ).fetchone()
    if row is None:
        row = conn.execute(
            _COPY_MENTION,
            {"old": evidence_id, "chunk": chunk_id},
        ).fetchone()
    return row[0] if row else None


def _swap_evidence(conn: Any, flow_id: str, source_id: str, swap: dict[str, str]) -> None:
    """Replace evidence ids in a flow's steps and in its summary; words stay."""
    if conn.execute(
        "SELECT 1 FROM cmap.process_flow WHERE id = %s FOR UPDATE", (flow_id,)
    ).fetchone() is None:
        return
    for old, new in swap.items():
        conn.execute(
            "UPDATE cmap.flow_step SET evidence_relation_ids = "
            "array_replace(array_remove(evidence_relation_ids, %(new)s::uuid), "
            "%(old)s::uuid, %(new)s::uuid) "
            "WHERE flow_id = %(flow)s AND %(old)s::uuid = ANY(evidence_relation_ids)",
            {"flow": flow_id, "old": old, "new": new},
        )
        conn.execute(
            "UPDATE cmap.process_flow SET main_steps = "
            "replace(main_steps::text, %(old)s, %(new)s)::jsonb "
            "WHERE id = %(flow)s AND main_steps IS NOT NULL",
            {"flow": flow_id, "old": old, "new": new},
        )
    conn.execute(
        "UPDATE cmap.process_flow SET sources = array_append(sources, %(source)s::uuid) "
        "WHERE id = %(flow)s AND NOT %(source)s::uuid = ANY(sources)",
        {"flow": flow_id, "source": source_id},
    )
