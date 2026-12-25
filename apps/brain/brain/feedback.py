"""Employees say an answer is wrong (#520 G4).

A complaint becomes a correction note, so it lands in the one queue where an
admin already approves corrections; approving it turns it into a source and
the map learns from it like from any other.

A complaint may point at one citation of the answer; an answer with only one
needs no pointing. The facts read from that statement count as disputed when
three people said so, or one person whose own work it is. A complaint that
points at nothing is only reviewed, so it never discredits what was right.

A disputed fact is still used, but every answer is told it is disputed. It
stands on the contradictions page as a row with the same fact on both sides,
which is also what raises the gap. That ends when the note is reviewed. People
see the fact in Oracle's words, never the quote: it may come from a mail.
"""

from __future__ import annotations

from typing import Any

from brain.extract.normalize import normalize_name

KINDS = {
    "wrong": "This is wrong",
    "out_of_date": "This is out of date",
    "incomplete": "Something is missing",
}
INDEPENDENT_REPORTS = 3
OWN_WORK = ("PERFORMS", "OWNS", "RESPONSIBLE_FOR", "APPROVES")

# "Incomplete" disputes nothing that was said.
_DISPUTED = (
    "SELECT d.relation_id FROM cmap.answer_feedback f "
    "JOIN cmap.correction_note n ON n.id = f.note_id AND n.status = 'open' "
    "CROSS JOIN LATERAL unnest(f.relation_ids) AS d(relation_id) "
    "WHERE f.kind <> 'incomplete' GROUP BY d.relation_id "
    "HAVING bool_or(d.relation_id = ANY(f.own_relation_ids)) "
    f"OR count(DISTINCT f.employee_id) >= {INDEPENDENT_REPORTS}"
)
_REVIEWED = "An admin reviewed what employees said about it."


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def same_statement(a: str, b: str) -> bool:
    """One of the two quotes contains the other."""
    a, b = _plain(a), _plain(b)
    return bool(a and b) and (a in b or b in a)


# The fact in Oracle's own words.
_FACT = (
    "(SELECT COALESCE(NULLIF(btrim(r.description), ''), a.surface_name || ' ' || "
    "lower(replace(r.rel_type, '_', ' ')) || ' ' || b.surface_name) "
    "FROM cmap.mention a, cmap.mention b "
    "WHERE a.id = r.from_mention_id AND b.id = r.to_mention_id)"
)


def cited_facts(conn: Any, citations: list[dict[str, Any]]) -> list[list[str]]:
    """For each citation, in order, the facts read from the statement it quotes."""
    chunk_ids = [str(c["chunk_id"]) for c in citations if c.get("chunk_id")]
    facts = conn.execute(
        "SELECT id::text, chunk_id::text, quote FROM cmap.relation "
        "WHERE chunk_id = ANY(%s::uuid[]) AND retracted_at IS NULL ORDER BY id",
        (chunk_ids,),
    ).fetchall() if chunk_ids else []
    return [
        [
            fact_id for fact_id, chunk_id, quote in facts
            if chunk_id == str(c.get("chunk_id")) and same_statement(quote, c.get("quote") or "")
        ]
        for c in citations
    ]


def _own(conn: Any, relation_ids: list[str], names: list[tuple[str, str]]) -> list[str]:
    """Those of the facts that say what this person, or their role, does or owns."""
    known = [(kind, normalize_name(text, kind)) for kind, text in names if text.strip()]
    if not relation_ids or not known:
        return []
    return [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT r.id::text FROM cmap.relation r "
            "JOIN cmap.mention m ON m.id = r.from_mention_id "
            "JOIN cmap.entity_alias a ON a.entity_id = m.entity_id "
            "WHERE r.id = ANY(%s::uuid[]) AND r.rel_type = ANY(%s) "
            "AND (a.entity_type, a.normalized_name) IN "
            "(SELECT * FROM unnest(%s::text[], %s::text[]))",
            (relation_ids, list(OWN_WORK), [k for k, _ in known], [n for _, n in known]),
        ).fetchall()
    ]


def record_feedback(
    conn: Any, turn_id: str, employee_id: str, kind: str, note: str,
    citation: int | None = None,
) -> str | None:
    """File one complaint about the caller's own answer; ``None`` when not theirs.

    ``citation`` is the number, from 1, of the citation it is about.
    """
    turn = conn.execute(
        "SELECT t.question, t.cited_facts, t.function_ids::text[] "
        "FROM cmap.conversation_turn t JOIN cmap.conversation c ON c.id = t.conversation_id "
        "WHERE t.id = %s AND c.employee_id = %s",
        (turn_id, employee_id),
    ).fetchone()
    if turn is None:
        return None
    question, cited, function_ids = turn
    name, role, job_title = conn.execute(
        "SELECT COALESCE(e.name, ''), COALESCE(e.role::text, ''), COALESCE(f.job_title, '') "
        "FROM public.employees e LEFT JOIN cmap.employee_flags f ON f.employee_id = e.id "
        "WHERE e.id = %s",
        (employee_id,),
    ).fetchone()
    if citation is None and len(cited) == 1:
        citation = 1
    facts = cited[citation - 1] if citation and citation <= len(cited) else []
    # Changing one's mind before anybody looked replaces the first complaint.
    conn.execute(
        "DELETE FROM cmap.correction_note n USING cmap.answer_feedback f WHERE n.id = f.note_id "
        "AND f.turn_id = %s AND f.employee_id = %s AND n.status = 'open'",
        (turn_id, employee_id),
    )
    said = conn.execute(
        f"SELECT {_FACT} FROM cmap.relation r WHERE r.id = ANY(%s::uuid[]) ORDER BY r.id LIMIT 1",
        (facts,),
    ).fetchone()
    about = f" (about: {said[0]})" if said else ""
    note_id = conn.execute(
        "INSERT INTO cmap.correction_note (employee_id, employee_name, function_id, page_ref, "
        "what_is_wrong, correction_text) VALUES (%s, %s, "
        "(SELECT id FROM cmap.function WHERE id = %s::uuid), '/map/ask', %s, %s) "
        "RETURNING id::text",
        (employee_id, name, function_ids[0] if len(function_ids) == 1 else None,
         f"{KINDS[kind]}: the answer to “{question}”{about}", note),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO cmap.answer_feedback (turn_id, employee_id, kind, question, note_id, "
        "relation_ids, own_relation_ids) VALUES (%s, %s, %s, %s, %s, %s::uuid[], %s::uuid[]) "
        "ON CONFLICT (turn_id, employee_id) DO UPDATE SET kind = EXCLUDED.kind, "
        "note_id = EXCLUDED.note_id, relation_ids = EXCLUDED.relation_ids, "
        "own_relation_ids = EXCLUDED.own_relation_ids, created_at = now()",
        (turn_id, employee_id, kind, question, note_id, facts,
         _own(conn, facts, [("Person", name), ("Role", role), ("Role", job_title)])),
    )
    sync_disputes(conn)
    return note_id


def sync_disputes(conn: Any) -> None:
    """Open a contradiction for each disputed fact; close those reviewed since."""
    conn.execute(
        "UPDATE cmap.contradiction SET status = 'resolved', resolution = %s "
        "WHERE status = 'open' AND kind = 'true_contradiction' AND relation_a = relation_b "
        f"AND NOT relation_a = ANY(ARRAY({_DISPUTED}))",
        (_REVIEWED,),
    )
    conn.execute(
        "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary) "
        "SELECT r.id, r.id, 'true_contradiction', "
        f"'Employees say this is no longer right: ' || {_FACT} "
        f"FROM cmap.relation r WHERE r.id IN ({_DISPUTED}) AND NOT EXISTS "
        "(SELECT 1 FROM cmap.contradiction c WHERE c.relation_a = r.id "
        " AND c.relation_b = r.id AND c.status = 'open')"
    )


def disputed_statements(conn: Any, chunk_ids: list[str]) -> dict[str, list[str]]:
    """The disputed statements of these passages, by passage."""
    found: dict[str, list[str]] = {}
    if chunk_ids:
        for chunk_id, quote in conn.execute(
            "SELECT DISTINCT r.chunk_id::text, r.quote FROM cmap.contradiction c "
            "JOIN cmap.relation r ON r.id = c.relation_a "
            "WHERE c.relation_a = c.relation_b AND c.status = 'open' "
            "AND c.kind = 'true_contradiction' AND r.chunk_id = ANY(%s::uuid[]) ORDER BY 1, 2",
            (chunk_ids,),
        ).fetchall():
            found.setdefault(chunk_id, []).append(quote)
    return found
