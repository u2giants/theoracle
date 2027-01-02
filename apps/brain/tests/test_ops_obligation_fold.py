"""Stage 5.2 proof against the disposable PostgreSQL evidence ledger."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from psycopg import Connection
from psycopg.rows import TupleRow
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.extract_observations import (
    ObservationDraft,
    ReadInput,
    SubjectCandidate,
    extract_observations,
)
from ops.fold_obligations import (
    BlindDecision,
    BlindInput,
    Observation,
    fold,
    rebuild_obligations,
    verify_before_alert,
)
from ops.intake_adapter import (
    Message,
    ingest_message,
    record_coverage_window,
    revoke_occurrence,
)
from ops.queue import enqueue_on_conn
from ops.triage import ModelProvenance, TriageDecision, triage_revision

START = datetime(2026, 1, 1, tzinfo=UTC)
DUE = START + timedelta(days=1)
CUTOFF = START + timedelta(days=2)
MODEL = ModelProvenance("synthetic seat", "synthetic host")


def _node(conn: Connection[TupleRow], kind: str, name: str, code: str | None = None) -> int:
    row = conn.execute(
        "INSERT INTO ops.node (kind, display_name) VALUES (%s, %s) RETURNING id", (kind, name),
    ).fetchone()
    assert row is not None
    node = int(row[0])
    if code is not None:
        conn.execute(
            "INSERT INTO ops.identifier (namespace, raw_code, normalized_code, node_id) "
            "VALUES ('synthetic', %s, %s, %s)", (code, code, node),
        )
    return node


def _message(
    conn: Connection[TupleRow], conversation: str, text: str, when: datetime = START,
    *, screen: bool = True, scope: str | None = None,
) -> tuple[int, int, int]:
    evidence_id = ingest_message(conn, Message(
        "mail", uuid4().hex, text, scope or conversation, text[:12], conversation_key=conversation,
        sent_at=when, author="Person A",
    ))
    row = conn.execute(
        "SELECT id, revision_id FROM ops.evidence_span WHERE evidence_id = %s", (evidence_id,),
    ).fetchone()
    assert row is not None
    span, revision = map(int, row)
    if screen:
        triage_revision(conn, evidence_id, revision, model=MODEL,
                        decision_fn=lambda *_: TriageDecision("no", True, "production", False))
    return evidence_id, span, revision


def _cover(
    conn: Connection[TupleRow], scope: str, start: datetime, end: datetime,
    *, held: int = 2, upstream: int | None = 2,
) -> None:
    record_coverage_window(
        conn, connector="mail", scope_key=scope, window_start=start, window_end=end,
        upstream_count=upstream, held_count=held,
    )


def test_forty_item_clause_scoping_no_false_broadcast(ops_db: Connection[TupleRow]) -> None:
    codes = [f"ITEM-{index:04}" for index in range(1, 41)]
    nodes = [_node(ops_db, "item", code, code) for code in codes]
    _, span, revision = _message(
        ops_db, "factory",
        ", ".join(codes) + "\nITEM-0001 PPS delayed 6 days waiting on fabric; "
        "remaining 39 items on schedule. Please check the framed canvas item.",
    )

    def read(_prompt: str, context: ReadInput) -> tuple[ObservationDraft, ...]:
        assert context.clauses[1] == "ITEM-0001 PPS delayed 6 days waiting on fabric"
        return (
            ObservationDraft(1, "blocker_reported"),
            ObservationDraft(3, "request_opened",
                             candidates=(SubjectCandidate(nodes[1], 0.42),)),
        )

    delay, ask = extract_observations(
        ops_db, span, model=MODEL, reader_fn=read, candidate_node_ids=(nodes[1],),
    )
    assert ops_db.execute(
        "SELECT observation_id, node_id, matched_code FROM ops.observation_subject"
    ).fetchall() == [(delay, nodes[0], codes[0])]
    assert ops_db.execute(
        "SELECT target_request_key, revision_id, model_seat, host, length(prompt_hash) "
        "FROM ops.observation WHERE id = %s", (ask,),
    ).fetchone() == ("unclear", revision, MODEL.model_seat, MODEL.host, 64)
    assert ops_db.execute(
        "SELECT candidate_node_id, status FROM ops.link_candidate WHERE observation_id = %s", (ask,),
    ).fetchall() == [(nodes[1], "undecided")]
    snapshot = rebuild_obligations(ops_db)
    assert list(snapshot.work_cases) == [nodes[0]]
    assert [entry.id for entry in snapshot.work_cases[nodes[0]].timeline] == [delay]


def test_no_id_ambiguous_exception_stays_candidate(ops_db: Connection[TupleRow]) -> None:
    orders = [_node(ops_db, "sales_order", code, code) for code in ("SO-001", "SO-002")]
    for index, code in enumerate(("SO-001", "SO-002")):
        _, prior_span, _ = _message(ops_db, f"retail-{index}", f"Please check {code}.")
        extract_observations(
            ops_db, prior_span, model=MODEL, reader_fn=lambda *_: (
                ObservationDraft(0, "request_opened"),
            ),
        )
    _, span, _ = _message(
        ops_db, "new retail conversation",
        "Can we give this Buyer the same carton label exception as last month?",
    )
    extract_observations(ops_db, span, model=MODEL, candidate_node_ids=tuple(orders),
                         reader_fn=lambda *_: (
        ObservationDraft(0, "request_opened",
                         candidates=tuple(SubjectCandidate(node, 0.5) for node in orders)),
    ))
    result = rebuild_obligations(ops_db)
    new = result.obligations[f"{span}:0"]
    assert new.state == "open_in_held_evidence" and not new.subjects
    assert new.candidate_link_count == result.excluded_candidate_count == 2
    assert ops_db.execute(
        "SELECT status FROM ops.link_candidate ORDER BY id"
    ).fetchall() == [("undecided",), ("undecided",)]
    assert {case.open_obligation_count for case in result.work_cases.values()} == {1}
    assert sum(case.excluded_candidate_count for case in result.work_cases.values()) == 2
    assert all(len(case.timeline) == 1 for case in result.work_cases.values())


def test_out_of_order_reply_and_replay(ops_db: Connection[TupleRow]) -> None:
    subject = _node(ops_db, "item", "Item 9", "ITEM-0009")
    _, answer_span, _ = _message(ops_db, "thread", "The linesheet is attached.", DUE)
    _, opening_span, _ = _message(ops_db, "thread", "Can you send the linesheet for ITEM-0009?")
    key = f"{opening_span}:0"
    opening = extract_observations(ops_db, opening_span, model=MODEL, reader_fn=lambda *_: (
        ObservationDraft(0, "request_opened"),
    ))

    def read_answer(_prompt: str, context: ReadInput) -> tuple[ObservationDraft, ...]:
        request, = context.open_requests
        assert request.key == key
        assert request.original_words == "Can you send the linesheet for ITEM-0009?"
        return ObservationDraft(0, "request_answered", target_request_key=key),

    answer = extract_observations(ops_db, answer_span, model=MODEL, reader_fn=read_answer)
    first = rebuild_obligations(ops_db)
    assert first.obligations[key].closed_by_observation_id == answer[0]
    assert first.obligations[key].state == "answered"
    assert [row.id for row in first.work_cases[subject].timeline] == list(opening)
    assert extract_observations(ops_db, answer_span, model=MODEL, reader_fn=read_answer) == answer
    assert rebuild_obligations(ops_db) == first
    assert ops_db.execute("SELECT count(*) FROM ops.observation").fetchone() == (2,)
    rows = [
        Observation(2, opening_span, "thread", START, "request_opened", request_key=key),
        Observation(1, answer_span, "thread", DUE, "request_answered", target_request_key=key),
    ]
    assert fold(rows) == fold(reversed(rows))
    assert fold(rows).obligations[key].closed_by_observation_id == 1


@pytest.mark.parametrize("assignment_delta, expected", [(-1, "mismatch"), (1, "unclear")])
def test_misrouted_licensing_ask_uses_dated_roles(
    ops_db: Connection[TupleRow], assignment_delta: int, expected: str,
) -> None:
    # OPS-7 in company-operations-and-systems-of-record.md assigns Licensor
    # approval of packaging designs to Licensing. A customs assignment does
    # not make the recipient the owner. A future assignment is also excluded.
    licensing = _node(ops_db, "role", "Licensing")
    customs = _node(ops_db, "role", "Customs")
    asked = _node(ops_db, "employee", "Person B")
    ops_db.execute(
        "INSERT INTO ops.role_assignment (person_node_id, role_node_id, valid_from, source_authority)"
        " VALUES (%s, %s, %s, 'synthetic directory')",
        (asked, customs, START + timedelta(days=assignment_delta)),
    )
    _, span, _ = _message(ops_db, "packaging", "Who has the Licensor's concept approval?")
    extract_observations(ops_db, span, model=MODEL, participant_node_ids=(asked,),
                         reader_fn=lambda *_: (
        ObservationDraft(0, "request_opened", asked_node_id=asked,
                         expected_role_node_id=licensing),
    ))
    result = rebuild_obligations(ops_db)
    assert result.obligations[f"{span}:0"].role_fit == expected


def _overdue_request(conn: Connection[TupleRow], conversation: str) -> tuple[str, int]:
    _, opening, _ = _message(conn, conversation, "Send the linesheet by tomorrow.")
    extract_observations(conn, opening, model=MODEL, reader_fn=lambda *_: (
        ObservationDraft(0, "request_opened", promised_due_at=DUE),
    ))
    rebuild_obligations(conn)
    return f"{opening}:0", opening


def test_blind_verifier_suppresses_alert_for_missing_coverage_or_answer(
    ops_db: Connection[TupleRow],
) -> None:
    key, opening = _overdue_request(ops_db, "overdue")
    _, answer, _ = _message(ops_db, "overdue", "The linesheet is attached.", DUE)
    _cover(ops_db, "overdue", START, CUTOFF, held=1)

    def unused(*_: object) -> BlindDecision:
        pytest.fail("incomplete coverage must suppress before a model call")

    result = verify_before_alert(ops_db, key, cutoff_at=CUTOFF, verifier_fn=unused)
    assert not result.alert_allowed and result.alert_suppressed_reason == "incomplete_coverage"
    _cover(ops_db, "overdue", START, CUTOFF)

    def read(_prompt: str, evidence: BlindInput) -> BlindDecision:
        assert evidence.original_words == "Send the linesheet by tomorrow."
        assert [span.span_id for span in evidence.spans] == [opening, answer]
        assert evidence.spans[-1].text == "The linesheet is attached."
        return BlindDecision("answered", (answer,))

    result = verify_before_alert(ops_db, key, cutoff_at=CUTOFF, verifier_fn=read)
    assert not result.alert_allowed and result.alert_suppressed_reason == "answer_found"
    assert ops_db.execute(
        "SELECT alert_suppressed_reason FROM ops.obligation_state WHERE request_key = %s", (key,),
    ).fetchone() == ("answer_found",)


def test_coverage_gap_and_last_copy_revocation(ops_db: Connection[TupleRow]) -> None:
    key, _ = _overdue_request(ops_db, "gapped")
    evidence_id, _, _ = _message(ops_db, "gapped", "I will look for it.", DUE)
    _cover(ops_db, "gapped", START, DUE)
    _cover(ops_db, "gapped", DUE + timedelta(minutes=5), CUTOFF)

    def read(*_: object) -> BlindDecision:
        return BlindDecision("still_waiting")

    assert verify_before_alert(
        ops_db, key, cutoff_at=CUTOFF, verifier_fn=read,
    ).alert_suppressed_reason == "incomplete_coverage"
    _cover(ops_db, "gapped", DUE, CUTOFF)
    assert verify_before_alert(ops_db, key, cutoff_at=CUTOFF, verifier_fn=read).alert_allowed
    assert revoke_occurrence(ops_db, evidence_id, "gapped", "I will look ")
    assert verify_before_alert(
        ops_db, key, cutoff_at=CUTOFF, verifier_fn=read,
    ).alert_suppressed_reason == "incomplete_coverage"
    assert ops_db.execute("SELECT count(*) FROM ops.obligation_state").fetchone() == (0,)


def test_contested_closure_requires_blind_support(ops_db: Connection[TupleRow]) -> None:
    key, _ = _overdue_request(ops_db, "contested")
    _, answer, _ = _message(ops_db, "contested", "The linesheet was sent.", DUE)
    extract_observations(ops_db, answer, model=MODEL, reader_fn=lambda *_: (
        ObservationDraft(0, "request_answered", target_request_key=key, contested=True),
    ))
    assert rebuild_obligations(ops_db).obligations[key].state == "unclear"
    _cover(ops_db, "contested", START, CUTOFF)
    checked = rebuild_obligations(
        ops_db, cutoff_at=CUTOFF, verifier_fn=lambda *_: BlindDecision("answered", (answer,)),
    )
    assert checked.obligations[key].state == "answered"
    assert checked.obligations[key].blind_verified
    assert ops_db.execute(
        "SELECT state, blind_verified FROM ops.obligation_state WHERE request_key = %s", (key,),
    ).fetchone() == ("answered", True)


def test_triage_retains_routine_operations_and_routes_private(
    ops_db: Connection[TupleRow],
) -> None:
    for verdict, automated, expected in [
        ("no", False, "deep"), ("no", True, "light_index"),
        ("yes", False, "quarantined"), ("uncertain", True, "quarantined"),
    ]:
        evidence, span, revision = _message(
            ops_db, "triage", "Synthetic operational turn.", screen=False,
        )
        decision = TriageDecision(verdict, True, "production", automated)
        result = triage_revision(ops_db, evidence, revision, model=MODEL,
                                 decision_fn=lambda *_, decision=decision: decision)
        assert result.needs_span_cut == (verdict != "no")
        assert result.reading_tier == expected
        assert result.decision.is_operations
        observed = extract_observations(ops_db, span, model=MODEL, reader_fn=lambda *_: (
            ObservationDraft(0, "request_opened"),
        ))
        assert bool(observed) == (verdict == "no")
    assert ops_db.execute(
        "SELECT count(*) FROM ops.triage_result WHERE is_operations AND host = %s", (MODEL.host,),
    ).fetchone() == (4,)
    with ops_db.transaction():
        ops_db.execute("SET LOCAL ROLE oracle_ops")
        assert ops_db.execute("SELECT count(*) FROM ops.observation").fetchone() == (0,)
        assert ops_db.execute("SELECT count(*) FROM ops.triage_result").fetchone() == (0,)
        ops_db.execute("RESET ROLE")


def test_blind_read_finds_unextracted_reply_with_shared_master_id(
    ops_db: Connection[TupleRow],
) -> None:
    _node(ops_db, "item", "Item X", "ITEM-X")
    _, opening, _ = _message(ops_db, "original", "Can you send the linesheet for ITEM-X?")
    extract_observations(ops_db, opening, model=MODEL, reader_fn=lambda *_: (
        ObservationDraft(0, "request_opened", promised_due_at=DUE),
    ))
    _, answer, _ = _message(
        ops_db, "different thread", "ITEM-X linesheet attached.", DUE, scope="original",
    )
    _, unrelated, _ = _message(
        ops_db, "unrelated thread", "ITEM-X-OTHER linesheet attached.", DUE, scope="original",
    )
    _cover(ops_db, "original", START, CUTOFF, held=3, upstream=3)
    rebuild_obligations(ops_db)

    def read(_prompt: str, evidence: BlindInput) -> BlindDecision:
        seen = {span.span_id for span in evidence.spans}
        assert answer in seen and unrelated not in seen
        return BlindDecision("answered", (answer,))

    verdict = verify_before_alert(ops_db, f"{opening}:0", cutoff_at=CUTOFF, verifier_fn=read)
    assert verdict.alert_suppressed_reason == "answer_found"


def test_erasure_cascades_and_excludes_observations_using_revoked_context(
    ops_db: Connection[TupleRow],
) -> None:
    evidence, first, revision = _message(ops_db, "erase", "Please send the linesheet.")
    _, later, _ = _message(ops_db, "erase", "Please provide the Sample.", DUE)
    for span in (first, later):
        extract_observations(ops_db, span, model=MODEL, reader_fn=lambda *_: (
            ObservationDraft(0, "request_opened"),
        ))
    assert len(rebuild_obligations(ops_db).obligations) == 2
    ops_db.execute(
        "UPDATE ops.evidence_revision SET body_text = NULL, erased_at = now() "
        "WHERE evidence_id = %s AND id = %s", (evidence, revision),
    )
    assert ops_db.execute(
        "SELECT count(*) FROM ops.observation WHERE evidence_span_id = %s", (first,),
    ).fetchone() == (0,)
    assert ops_db.execute("SELECT count(*) FROM ops.obligation_state").fetchone() == (0,)
    assert not rebuild_obligations(ops_db).obligations


def test_extract_answer_before_opening(ops_db: Connection[TupleRow]) -> None:
    _, answer, _ = _message(ops_db, "late ask", "Sent.", DUE)
    _, opening, _ = _message(ops_db, "late ask", "Send the linesheet?")
    key = f"{opening}:0"
    reply, = extract_observations(ops_db, answer, model=MODEL, reader_fn=lambda *_: (
        ObservationDraft(0, "request_answered", target_request_key=key),
    ))
    assert not rebuild_obligations(ops_db).obligations
    extract_observations(ops_db, opening, model=MODEL, reader_fn=lambda *_: (
        ObservationDraft(0, "request_opened"),
    ))
    assert rebuild_obligations(ops_db).obligations[key].closed_by_observation_id == reply


def test_reprocess_after_context_erasure(ops_db: Connection[TupleRow]) -> None:
    _, _, revision = _message(ops_db, "context", "Earlier context.")
    _, span, _ = _message(ops_db, "context", "Send the linesheet?", DUE)

    def read(_prompt: str, context: ReadInput) -> tuple[ObservationDraft, ...]:
        return ObservationDraft(0, "request_opened", why_job_needs_it=(
            "old" if context.thread_turns else "fresh"
        )),

    original = extract_observations(ops_db, span, model=MODEL, reader_fn=read)
    ops_db.execute(
        "UPDATE ops.evidence_revision SET body_text = NULL, erased_at = now() WHERE id = %s",
        (revision,),
    )
    assert not rebuild_obligations(ops_db).obligations
    fresh = extract_observations(ops_db, span, model=MODEL, reader_fn=read)
    assert fresh != original
    assert extract_observations(ops_db, span, model=MODEL, reader_fn=read) == fresh
    assert ops_db.execute(
        "SELECT id, why_job_needs_it, context_span_ids FROM ops.readable_observation"
    ).fetchall() == [(fresh[0], "fresh", [])]
    assert rebuild_obligations(ops_db).obligations[f"{span}:0"].opening.id == fresh[0]


def test_unscreened_shared_code_blocks_alert(ops_db: Connection[TupleRow]) -> None:
    _node(ops_db, "item", "Item X", "ITEM-X")
    _, opening, _ = _message(ops_db, "ask", "Send ITEM-X?")
    extract_observations(ops_db, opening, model=MODEL, reader_fn=lambda *_: (
        ObservationDraft(0, "request_opened", promised_due_at=DUE),
    ))
    _message(ops_db, "other", "ITEM-X-OTHER sent.", DUE, scope="ask", screen=False)
    _cover(ops_db, "ask", START, CUTOFF)
    key = f"{opening}:0"
    assert verify_before_alert(
        ops_db, key, cutoff_at=CUTOFF, verifier_fn=lambda *_: BlindDecision("still_waiting"),
    ).alert_allowed
    _message(ops_db, "reply", "ITEM-X sent.", DUE, scope="ask", screen=False)
    _cover(ops_db, "ask", START, CUTOFF, held=3, upstream=3)
    result = verify_before_alert(
        ops_db, key, cutoff_at=CUTOFF, verifier_fn=lambda *_: pytest.fail("unscreened turn"),
    )
    assert not result.alert_allowed and result.alert_suppressed_reason == "incomplete_coverage"


def test_historical_replay_preserves_current_snapshots(ops_db: Connection[TupleRow]) -> None:
    key, _ = _overdue_request(ops_db, "history")
    _node(ops_db, "item", "Item X", "ITEM-X")
    _, later, _ = _message(ops_db, "history", "Sent. Check ITEM-X?", DUE)
    extract_observations(ops_db, later, model=MODEL, reader_fn=lambda *_: (
        ObservationDraft(0, "request_answered", target_request_key=key),
        ObservationDraft(1, "request_opened"),
    ))
    rebuild_obligations(ops_db)
    past = rebuild_obligations(ops_db, cutoff_at=START)
    assert list(past.obligations) == [key] and not past.work_cases
    assert past.obligations[key].state == "open_in_held_evidence"
    assert dict(ops_db.execute("SELECT request_key, state FROM ops.obligation_state")) == {
        key: "answered", f"{later}:1": "open_in_held_evidence",
    }
    assert ops_db.execute("SELECT open_obligation_count FROM ops.work_case").fetchall() == [(1,)]


def test_late_opening_requeues_only_unresolved_live_replies(ops_db: Connection[TupleRow]) -> None:
    evidence, answer, revision = _message(ops_db, "thread", "ITEM-X sent.", DUE)
    _node(ops_db, "item", "Item X", "ITEM-X")
    enqueue_on_conn(ops_db, f"mail:{evidence}", "observations", "a" * 64, {
        "mode": "live", "evidence_id": evidence, "revision_id": revision,
    })
    _, other, _ = _message(ops_db, "thread", "Other reply.", DUE)
    for span in (answer, other):
        extract_observations(ops_db, span, model=MODEL, reader_fn=lambda *_: (
            ObservationDraft(0, "request_answered"),
        ))
    _, opening, _ = _message(ops_db, "thread", "Please send ITEM-X.")
    extract_observations(ops_db, opening, model=MODEL, reader_fn=lambda *_: (
        ObservationDraft(0, "request_opened"),
    ))
    assert ops_db.execute(
        "SELECT work_piece_key FROM ops.job WHERE work_piece_key LIKE 'reply:%'"
    ).fetchall() == [(f"reply:{revision}",)]
    extract_observations(ops_db, answer, model=MODEL, reader_fn=lambda _, context: (
        ObservationDraft(0, "request_answered", target_request_key=context.open_requests[0].key),
    ))
    result = rebuild_obligations(ops_db)
    assert result.obligations[f"{opening}:0"].state == "answered"
    case, = result.work_cases.values()
    assert len(case.timeline) == 2
