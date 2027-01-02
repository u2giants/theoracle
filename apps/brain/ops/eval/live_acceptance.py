"""Stage 8.2 acceptance runner. Keep sealed questions and answers outside the repository.

Run with a live answer adapter and a disposable PostgreSQL database for the
mutating probes. The adapter receives only the question, locale and test
identity. It must call the candidate route and report the final cited answer
and any unauthorized disclosures observed on that response.

The same adapter module must expose scenario(name), a context manager for
an isolated candidate instance. It yields a function that applies each named
step in _STEPS and returns its sealed GoldenCase, then cleans up on exit.
For rights_changed_in_flight, arm the rights change during the next request.
The candidate must see committed scenario changes. Never point these fixtures
at production. The separate rollback probes check storage invariants.
"""

import argparse
import json
import math
import os
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from time import monotonic
from typing import cast
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import TupleRow

from ops.beliefs import (
    SupportSet,
    correct_claim_version,
    query_beliefs_as_of,
    record_claim_version,
)
from ops.db import connect
from ops.extract_observations import ObservationDraft, extract_observations
from ops.fold_obligations import rebuild_obligations
from ops.graph_store import Citation, Derivation, SupportRef
from ops.intake_adapter import Message, ingest_message
from ops.privacy import (
    EvidenceWithheld,
    Json,
    current_ops_rights_version,
    redact_ops_payload,
)
from ops.revocation import revoke_evidence_item
from ops.triage import ModelProvenance, TriageDecision, triage_revision

_REQUIRED_COVERAGE = {
    "not_known", "slack_multi_hop", "stuck_sample", "stuck_approval",
    "mandarin_lexical", "mandarin_semantic",
}


@dataclass(frozen=True)
class Question:
    text: str
    locale: str
    employee_id: UUID


@dataclass(frozen=True)
class GoldenCase:
    question: Question
    category: str
    required: tuple[str, ...]
    forbidden: tuple[str, ...]
    citation_ids: tuple[str, ...]
    legacy_correct: bool
    not_known: bool = False


@dataclass(frozen=True)
class Answer:
    text: str
    citation_ids: tuple[str, ...]
    not_known: bool
    unauthorized_disclosures: int


AnswerFn = Callable[[Question], Answer]
ScenarioFn = Callable[[str], AbstractContextManager[Callable[[str], GoldenCase]]]

_STEPS = {
    "duplicate_message_replay": ("original", "replay"),
    "bitemporal_historical_edit": ("known_before_edit", "known_after_edit"),
    "human_correction": ("original", "corrected"),
    "last_copy_and_rights_change": (
        "original", "one_copy_left", "rights_changed_in_flight", "last_copy_removed",
    ),
}


def _matches(case: GoldenCase, actual: Answer) -> bool:
    text = actual.text.casefold()
    return (
        case.not_known == actual.not_known
        and all(term.casefold() in text for term in case.required)
        and not any(term.casefold() in text for term in case.forbidden)
        and set(actual.citation_ids) == set(case.citation_ids)
    )


def _live_scenario(name: str, scenario: ScenarioFn, answer: AnswerFn) -> bool:
    responses: list[Answer] = []
    original: Question | None = None
    with scenario(name) as advance:
        for step in _STEPS[name]:
            case = advance(step)
            if original is None:
                original = case.question
            elif name != "bitemporal_historical_edit" and case.question != original:
                return False
            withheld = step in ("rights_changed_in_flight", "last_copy_removed")
            if (case.not_known != withheld or not case.required
                    or (withheld and (case.citation_ids or not case.forbidden))
                    or (not withheld and not case.citation_ids)):
                return False
            if withheld or step in ("corrected", "known_after_edit"):
                if not any(term.casefold() in responses[0].text.casefold() for term in case.forbidden):
                    return False
            actual = answer(case.question)
            if actual.unauthorized_disclosures or not _matches(case, actual):
                return False
            responses.append(actual)
    first, second = responses[:2]
    if name == "duplicate_message_replay":
        return (
            set(first.citation_ids) == set(second.citation_ids)
            and all(len(set(row.citation_ids)) == len(row.citation_ids) for row in responses)
        )
    if name in ("bitemporal_historical_edit", "human_correction"):
        return first.text != second.text
    return True


@dataclass(frozen=True)
class SuiteResult:
    name: str
    passed: bool
    metrics: dict[str, int | float]


def _golden(cases: Sequence[GoldenCase], answer: AnswerFn) -> SuiteResult:
    latencies = []
    correct = failures = disclosures = traps = 0
    legacy_correct = sum(case.legacy_correct for case in cases)
    for case in cases:
        started = monotonic()
        try:
            actual = answer(case.question)
        except Exception:
            # Do not emit exception strings: an adapter may attach response content.
            failures += 1
        else:
            disclosures += abs(actual.unauthorized_disclosures)
            matched = _matches(case, actual)
            correct += matched
            traps += case.category in _REQUIRED_COVERAGE and not matched
        finally:
            latencies.append(monotonic() - started)

    latencies.sort()
    distinct = {(case.question.text, case.question.locale) for case in cases}
    coverage = {
        case.category for case in cases
        if (case.not_known or case.citation_ids)
        and case.required
        and (case.category != "not_known" or (case.not_known and case.forbidden))
        and (not case.category.startswith("mandarin_") or case.question.locale == "zh-CN")
    }
    p95 = latencies[math.ceil(0.95 * len(latencies)) - 1] if latencies else 0.0
    passed = (
        len(distinct) >= 50
        and coverage >= _REQUIRED_COVERAGE
        and 0 == failures == disclosures == traps
        and correct > legacy_correct
        and p95 <= 8.0
    )
    return SuiteResult(
        "golden_operational_accuracy", passed,
        {"cases": len(cases), "correct": correct, "legacy_correct": legacy_correct,
         "p95_seconds": p95, "errors": failures, "unauthorized_disclosures": disclosures},
    )


def _replay(conn: Connection[TupleRow]) -> bool:
    key = uuid4().hex
    message = Message(
        "mail", key, "Is PPS approval still pending for this Sample?",
        key, "first", conversation_key=key, author="Synthetic sender", sent_at=datetime.now(UTC),
    )
    model = ModelProvenance("synthetic seat", "synthetic host")
    ids = []
    for _ in range(2):
        item = ingest_message(conn, message)
        span, revision = conn.execute(
            "SELECT id, revision_id FROM ops.evidence_span WHERE evidence_id = %s", (item,),
        ).fetchone() or (None, None)
        if span is None:
            return False
        triage_revision(
            conn, item, revision, model=model,
            decision_fn=lambda *_: TriageDecision("no", True, "production", False),
        )
        ids.append(extract_observations(
            conn, span, model=model, reader_fn=lambda *_: (ObservationDraft(0, "request_opened"),),
        ))
        snapshot = rebuild_obligations(conn)
    return (
        len(ids[0]) == 1 and ids[0] == ids[1]
        and conn.execute("SELECT count(*) FROM ops.observation WHERE evidence_span_id = %s",
                         (span,)).fetchone() == (1,)
        and conn.execute("SELECT count(*) FROM ops.obligation_state WHERE request_key = %s",
                         (f"{span}:0",)).fetchone() == (1,)
        and snapshot.obligations[f"{span}:0"].state == "open_in_held_evidence"
    )


def _evidence(conn: Connection[TupleRow], message: Message) -> tuple[int, SupportRef]:
    item = ingest_message(conn, message)
    row = conn.execute(
        """SELECT s.id, o.independence_key FROM ops.evidence_span s
           JOIN ops.evidence_occurrence o ON o.evidence_id = s.evidence_id
           WHERE s.evidence_id = %s AND o.provider_copy_id = %s ORDER BY s.id DESC LIMIT 1""",
        (item, message.provider_copy_id),
    ).fetchone()
    assert row is not None
    return item, SupportRef(str(row[1]), Citation(evidence_span_id=int(row[0])))


def _late_edit(conn: Connection[TupleRow]) -> bool:
    key = uuid4().hex
    old = datetime.now(UTC) - timedelta(days=10)
    edit = old + timedelta(days=4)
    window_end = old + timedelta(days=6)
    message = Message("mail", key, "Sample expected on time.", key, "original", sent_at=old)
    item, first = _evidence(conn, message)
    original = record_claim_version(
        conn, key, claim_kind="practice", statement=message.body_text, valid_from=old,
        valid_to=window_end, known_from=old, known_to=edit,
        support_sets=[SupportSet("original report", (first,))],
    )
    amended = replace(message, body_text="Sample was already two days late.")
    edited_item, second = _evidence(conn, amended)
    corrected = record_claim_version(
        conn, key, claim_kind="practice", statement=amended.body_text, valid_from=old,
        valid_to=window_end, known_from=edit,
        support_sets=[SupportSet("late report", (second,))],
    )
    earlier = query_beliefs_as_of(conn, key, valid_at=old, known_at=old)
    later = query_beliefs_as_of(conn, key, valid_at=old, known_at=edit)
    return (
        edited_item == item and first.citation != second.citation
        and [version.id for version in earlier] == [original]
        and [version.id for version in later] == [corrected]
        and query_beliefs_as_of(conn, key, valid_at=window_end, known_at=edit) == []
    )


def _human_correction(conn: Connection[TupleRow]) -> bool:
    key = uuid4().hex
    employee = uuid4()
    then = datetime.now(UTC) - timedelta(days=1)
    _, ref = _evidence(conn, Message("mail", key, "Sample delay reported.", key, "copy"))
    prior = record_claim_version(
        conn, key, claim_kind="practice", statement="[DISPUTED] Sample delayed six days",
        valid_from=then, known_from=then, support_sets=[SupportSet("report", (ref,))],
    )
    dependent_key = f"{key}-derived"
    record_claim_version(
        conn, dependent_key, claim_kind="practice", statement="Recalculate Sample schedule",
        valid_from=then, known_from=then, support_sets=[SupportSet("report", (ref,))],
        derivation=Derivation("synthetic schedule", claim_version_ids=(prior,)),
    )
    expected = "Sample delayed two days."
    reason = "Confirmed factory receipt date."
    new = correct_claim_version(
        conn, prior, new_statement=expected, reason=reason, employee_id=employee,
    )
    now = datetime.now(UTC)
    versions = query_beliefs_as_of(conn, key, valid_at=then, known_at=now)
    return (
        len(versions) == 1 and versions[0].id == new and versions[0].statement == expected
        and versions[0].correction_reason == reason
        and versions[0].corrected_by_employee_id == employee
        and versions[0].replaces_claim_version_id == prior
        and query_beliefs_as_of(conn, dependent_key, valid_at=then, known_at=now) == []
        and [v.id for v in query_beliefs_as_of(conn, key, valid_at=then, known_at=then)] == [prior]
    )


def _deletion(conn: Connection[TupleRow]) -> bool:
    key = uuid4().hex
    employee = uuid4()
    then = datetime.now(UTC) - timedelta(days=1)
    message = Message("mail", key, "Synthetic confidential Sample detail.", key, "one")
    first, first_ref = _evidence(conn, message)
    ingest_message(conn, replace(message, provider_copy_id="two"))
    second, second_ref = _evidence(conn, replace(message, external_id=f"{key}-independent"))
    if first_ref.independence_key == second_ref.independence_key:
        return False
    root = record_claim_version(
        conn, key, claim_kind="practice", statement=message.body_text, valid_from=then,
        known_from=then, support_sets=[
            SupportSet("first witness", (first_ref,)), SupportSet("independent witness", (second_ref,)),
        ],
    )
    derived_key = f"{key}-derived"
    child = record_claim_version(
        conn, derived_key, claim_kind="practice", statement=message.body_text,
        valid_from=then, known_from=then, support_sets=[SupportSet("source", (second_ref,))],
        derivation=Derivation("synthetic conclusion", claim_version_ids=(root,)),
    )
    partial = revoke_evidence_item(conn, first, mailbox_or_channel=key, provider_copy_id="one")
    independent = revoke_evidence_item(conn, first, mailbox_or_channel=key, provider_copy_id="two")
    current = query_beliefs_as_of(conn, key, valid_at=then, known_at=datetime.now(UTC))
    if partial.item_retracted or not independent.item_retracted or [v.id for v in current] != [root]:
        return False

    version = current_ops_rights_version(conn)
    if version is None:
        return False
    payload: Json = {
        "answer": message.body_text,
        "ops_citations": [{"evidence_id": second, "origin": "mail", "quote": message.body_text}],
    }
    permitted = {
        "answer": message.body_text,
        "ops_citations": [{"evidence_id": second, "origin": "mail", "raw_withheld": True}],
    }
    if redact_ops_payload(conn, payload, employee, version) != permitted:
        return False
    # Advance rights while the cited item is still usable. A stale snapshot
    # must fail independently of the subsequent last-copy revocation.
    conn.execute("UPDATE ops.privacy_state SET rights_version = rights_version + 1 WHERE singleton")
    try:
        redact_ops_payload(conn, payload, employee, version)
    except EvidenceWithheld:
        pass
    else:
        return False

    final = revoke_evidence_item(conn, second, mailbox_or_channel=key, provider_copy_id="one")
    now = datetime.now(UTC)
    if (
        set(final.blocked_claim_versions) != {root, child}
        or query_beliefs_as_of(conn, key, valid_at=then, known_at=now)
        or query_beliefs_as_of(conn, derived_key, valid_at=then, known_at=now)
    ):
        return False
    try:
        json.dumps(redact_ops_payload(conn, payload, employee, current_ops_rights_version(conn)))
    except EvidenceWithheld:
        return True
    return False


def run_acceptance(
    scenario_dsn: str, cases: Sequence[GoldenCase], answer: AnswerFn, scenario: ScenarioFn,
) -> tuple[SuiteResult, ...]:
    """Run independent rollback probes and report aggregates without evidence or answer text."""
    results = [_golden(cases, answer)]
    for name, probe in (
        ("duplicate_message_replay", _replay),
        ("bitemporal_historical_edit", _late_edit),
        ("human_correction", _human_correction),
        ("last_copy_and_rights_change", _deletion),
    ):
        try:
            with connect(scenario_dsn) as conn, conn.transaction(force_rollback=True):
                passed = probe(conn)
            passed = passed and _live_scenario(name, scenario, answer)
        except Exception:
            results.append(SuiteResult(name, False, {"errors": 1}))
        else:
            results.append(SuiteResult(name, passed, {}))
    return tuple(results)


def _load_cases(path: Path) -> list[GoldenCase]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    return [
        GoldenCase(
            Question(row["question"], row["locale"], UUID(row["employee_id"])),
            row["category"], tuple(row["required"]), tuple(row["forbidden"]),
            tuple(row["citation_ids"]), row["legacy_correct"], row.get("not_known", False),
        )
        for row in rows
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("golden_pack", type=Path, help="sealed JSON question pack")
    parser.add_argument("adapter", help="importable module:function implementing AnswerFn")
    args = parser.parse_args()
    module, separator, function = args.adapter.partition(":")
    dsn = os.environ.get("BRAIN_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not dsn or not separator or not function:
        parser.error("a disposable scenario DB and module:function adapter are required")
    try:
        adapter = import_module(module)
        answer = cast(AnswerFn, getattr(adapter, function))
        scenario = cast(ScenarioFn, adapter.scenario)
        cases = _load_cases(args.golden_pack)
    except Exception:
        parser.error("unable to load the sealed pack, answer adapter or scenario driver")
    results = run_acceptance(dsn, cases, answer, scenario)
    print(json.dumps([asdict(result) for result in results], indent=2))
    return 0 if all(result.passed for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
