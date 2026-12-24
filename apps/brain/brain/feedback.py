"""Employees say an answer is wrong (#520 G4).

A complaint becomes a correction note, so it lands in the one queue where an
admin already approves corrections; approving it turns it into a source and
the map learns from it like from any other.

Until then a passage counts as disputed when three people complained about
answers resting on it, or one person whose own work it describes. A disputed
passage is still used, but every answer is told it is disputed, and a gap asks
what is right. Both end by themselves when the note is applied or dismissed.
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
    "SELECT c.chunk_id FROM cmap.answer_feedback f "
    "JOIN cmap.correction_note n ON n.id = f.note_id AND n.status = 'open' "
    "CROSS JOIN LATERAL unnest(f.chunk_ids) AS c(chunk_id) "
    "WHERE f.kind <> 'incomplete' {only} GROUP BY c.chunk_id "
    "HAVING bool_or(c.chunk_id = ANY(f.own_chunk_ids)) "
    f"OR count(DISTINCT f.employee_id) >= {INDEPENDENT_REPORTS}"
)


def _own_chunks(conn: Any, chunk_ids: list[str], name: str, role: str) -> list[str]:
    """The passages saying what this person, or their role, does or owns."""
    names = [
        (kind, normalize_name(text, kind))
        for kind, text in (("Person", name), ("Role", role))
        if text.strip()
    ]
    if not chunk_ids or not names:
        return []
    return [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT m.chunk_id::text FROM cmap.mention m "
            "JOIN cmap.relation r ON r.from_mention_id = m.id AND r.retracted_at IS NULL "
            " AND r.rel_type = ANY(%s) "
            "JOIN cmap.entity_alias a ON a.entity_id = m.entity_id "
            "WHERE m.chunk_id = ANY(%s::uuid[]) AND (a.entity_type, a.normalized_name) IN "
            "(SELECT * FROM unnest(%s::text[], %s::text[]))",
            (list(OWN_WORK), chunk_ids, [k for k, _ in names], [n for _, n in names]),
        ).fetchall()
    ]


def record_feedback(
    conn: Any, turn_id: str, employee_id: str, kind: str, note: str
) -> str | None:
    """File one complaint about the caller's own answer; ``None`` when not theirs."""
    turn = conn.execute(
        "SELECT t.question, t.chunk_ids::text[], t.function_ids::text[] "
        "FROM cmap.conversation_turn t JOIN cmap.conversation c ON c.id = t.conversation_id "
        "WHERE t.id = %s AND c.employee_id = %s",
        (turn_id, employee_id),
    ).fetchone()
    if turn is None:
        return None
    question, chunk_ids, function_ids = turn
    name, role = conn.execute(
        "SELECT COALESCE(name, ''), COALESCE(role::text, '') FROM public.employees WHERE id = %s",
        (employee_id,),
    ).fetchone()
    # Changing one's mind before anybody looked replaces the first complaint.
    conn.execute(
        "DELETE FROM cmap.correction_note n USING cmap.answer_feedback f WHERE n.id = f.note_id "
        "AND f.turn_id = %s AND f.employee_id = %s AND n.status = 'open'",
        (turn_id, employee_id),
    )
    note_id = conn.execute(
        "INSERT INTO cmap.correction_note (employee_id, employee_name, function_id, page_ref, "
        "what_is_wrong, correction_text) VALUES (%s, %s, "
        "(SELECT id FROM cmap.function WHERE id = %s::uuid), '/map/ask', %s, %s) "
        "RETURNING id::text",
        (employee_id, name, function_ids[0] if len(function_ids) == 1 else None,
         f"{KINDS[kind]}: the answer to “{question}”", note),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO cmap.answer_feedback (turn_id, employee_id, kind, question, note_id, "
        "chunk_ids, own_chunk_ids) VALUES (%s, %s, %s, %s, %s, %s::uuid[], %s::uuid[]) "
        "ON CONFLICT (turn_id, employee_id) DO UPDATE SET kind = EXCLUDED.kind, "
        "note_id = EXCLUDED.note_id, own_chunk_ids = EXCLUDED.own_chunk_ids, created_at = now()",
        (turn_id, employee_id, kind, question, note_id, chunk_ids,
         _own_chunks(conn, chunk_ids, name, role)),
    )
    return note_id


def disputed_chunks(conn: Any, chunk_ids: list[str]) -> set[str]:
    """Which of these passages are disputed right now."""
    if not chunk_ids:
        return set()
    only = "AND f.chunk_ids && %s::uuid[] AND c.chunk_id = ANY(%s::uuid[])"
    rows = conn.execute(_DISPUTED.format(only=only), (chunk_ids, chunk_ids)).fetchall()
    return {str(r[0]) for r in rows}


def disputed_questions(conn: Any) -> list[tuple[str, str, int]]:
    """(first note id, question, people) for every answer resting on a disputed passage."""
    return conn.execute(
        "SELECT min(f.note_id::text), f.question, count(DISTINCT f.employee_id) "
        "FROM cmap.answer_feedback f "
        "JOIN cmap.correction_note n ON n.id = f.note_id AND n.status = 'open' "
        f"WHERE f.kind <> 'incomplete' AND f.chunk_ids && ARRAY({_DISPUTED.format(only='')}) "
        "GROUP BY f.question ORDER BY 1",
    ).fetchall()
