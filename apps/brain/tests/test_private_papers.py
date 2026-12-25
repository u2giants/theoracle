"""#2047: one person's private papers never reach Oracle, whatever the email says.

Every paper here is made up.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain import decisions
from brain.intake import email_files, private_papers
from brain.read import pipeline
from brain.read.pipeline import handle_read_source

PAPERS = {
    "person_pay": "Payroll journal, week 12. Jane Sample: gross pay 1,000.00, net pay 800.00",
    "person_tax": "Form 1040 estimate for Jane and John Sample. Taxable income 90,000",
    "person_medical": "Patient: Jane Sample. Diagnosis: sprained wrist. Physician: Dr. Test",
    "person_retirement": "401(k) distribution election. Participant: Jane Sample. Lump sum",
    "person_employment": "Performance improvement plan. Employee: Jane Sample. Final warning",
    "person_identity": "Passport of Jane Sample, born 1 January 1980",
    "person_bank": "Direct deposit form for Jane Sample, routing number and account number",
    "unsure": "Jane Sample 4,120.55 paid from account ending 11",
}
REPORTS = {
    "royalty": "Royalty report Q2: net sales 120,000.00, royalty rate 12%, due 14,400.00",
    "sales": "Sales by customer, May: Sample Stores 40,000 units",
    "audit": "Royalty audit report: findings on underreported sales of licensed goods",
}


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Stand in for the cheap model: it knows the made-up papers above."""
    texts: list[str] = []

    def post(state: str, questions: dict[str, Any], **_: Any) -> dict[str, Any]:
        texts.append(state)
        assert set(questions["paper"]["criteria"]) == set(private_papers.CRITERIA)
        kind = next((k for k, t in PAPERS.items() if t in state), private_papers.BUSINESS)
        return {"answers": {"paper": {"choice": kind}}}

    monkeypatch.setattr(decisions, "post_decision", post)
    return texts


def _read(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, text: str, *, origin: str = "email"
) -> str:
    monkeypatch.setattr(email_files, "may_read", lambda source_id: True)
    monkeypatch.setattr(pipeline, "embed_and_store", lambda *a, **k: None)
    monkeypatch.setattr(
        pipeline.function_assign_mod, "assign_sources_functions", lambda *a, **k: None
    )
    db.execute("DELETE FROM cmap.message_file")
    storage.upload("p/paper.txt", text.encode(), "text/plain")
    sid = db.execute(
        "INSERT INTO cmap.source (kind, title, original_filename, storage_path, sha256, "
        "bytes, read_state, origin, provider_item_type) VALUES ('text', 'x', 'x.txt', "
        "'p/paper.txt', 'paper-sha', 1, 'queued', %s, 'attachment') RETURNING id::text",
        (origin,),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.message_file (origin, message_ref, thread_key, file_ref, surface, "
        "name_key, sha256, status, source_id) VALUES (%s, 'm1', 't1', 'f1', 'attachment', "
        "'x.txt', 'paper-sha', 'ready', %s::uuid)",
        (origin, sid),
    )
    db.commit()
    handle_read_source({"id": None, "payload": {"source_id": sid}})
    return sid


def _count(db: Any, table: str, column: str, sid: str) -> int:
    return db.execute(
        f"SELECT count(*) FROM cmap.{table} WHERE {column} = %s::uuid", (sid,)
    ).fetchone()[0]


@pytest.mark.parametrize("kind", PAPERS)
def test_a_private_paper_is_not_stored(
    db: Any, storage: Any, seen: list[str], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    sid = _read(db, storage, monkeypatch, PAPERS[kind])
    assert len(seen) == 1
    assert _count(db, "source", "id", sid) == _count(db, "chunk", "source_id", sid) == 0
    assert storage.list() == []
    assert db.execute(
        "SELECT status, gap_reason, name_key, sha256 FROM cmap.message_file"
    ).fetchall() == [("gap", f"private_paper:{kind}", None, None)]


@pytest.mark.parametrize("name", REPORTS)
def test_business_reports_are_read(
    db: Any, storage: Any, seen: list[str], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    sid = _read(db, storage, monkeypatch, REPORTS[name])
    assert len(seen) == 1 and _count(db, "chunk", "source_id", sid) == 1


def test_a_file_read_before_is_closed_and_can_be_opened_again(
    db: Any, storage: Any, seen: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _read(db, storage, monkeypatch, REPORTS["sales"])
    storage.upload("p/paper.txt", PAPERS["person_pay"].encode(), "text/plain")
    handle_read_source({"id": None, "payload": {"source_id": sid}})
    assert db.execute(
        "SELECT visibility_scope, map_eligible, quarantine_reason, read_state "
        "FROM cmap.source WHERE id = %s::uuid",
        (sid,),
    ).fetchone() == ("restricted", False, "private_paper", "skipped")
    assert _count(db, "chunk", "source_id", sid) == 1


def test_without_an_answer_nothing_is_stored(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_: Any, **kwargs: Any) -> None:
        raise kwargs["error_cls"]("down")

    monkeypatch.setattr(decisions, "post_decision", down)
    with pytest.raises(private_papers.PrivateCheckUnavailableError):
        _read(db, storage, monkeypatch, REPORTS["sales"])
    assert db.execute("SELECT count(*) FROM cmap.chunk").fetchone() == (0,)


def test_other_sources_are_not_asked(
    db: Any, storage: Any, seen: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _read(db, storage, monkeypatch, PAPERS["person_pay"], origin="teams_chat")
    assert seen == [] and _count(db, "chunk", "source_id", sid) == 1


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("Taxpayer 123-45-6789", True),
        ("Employee ***-**-6789", True),
        ("Recipient's TIN XXX-XX-6789", True),
        ("SSN: 123456789", True),
        ("Social security number 123 45 6789", True),
        ("Card XXXX XXXX XXXX 6789", False),
        ("Phone 212-555-0100, item 123-45-678", False),
        ("Order 9123-45-67890, EIN 12-3456789", False),
    ],
)
def test_a_social_security_number_refuses_without_asking(
    seen: list[str], text: str, refused: bool
) -> None:
    kind = private_papers.private_kind(["Royalty report", text])
    assert kind == (private_papers.IDENTITY if refused else None)
    assert len(seen) == (0 if refused else 1)


def test_an_unknown_answer_is_not_a_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        decisions, "post_decision", lambda *a, **k: {"answers": {"paper": {"choice": "?"}}}
    )
    with pytest.raises(private_papers.PrivateCheckUnavailableError):
        private_papers.private_kind(["Sales report"])


def test_private_words_deep_in_a_long_file_are_shown_to_the_model() -> None:
    text = "ordinary line\n" * 5000 + "net pay of Jane Sample" + "\nordinary line" * 5000
    shown = private_papers.excerpt([text])
    assert "net pay of Jane Sample" in shown and len(shown) < 8000


def test_the_end_of_a_long_form_is_shown_to_the_model() -> None:
    assert "Jane Sample" in private_papers.excerpt(["form text\n" * 5000 + "Jane Sample"])
