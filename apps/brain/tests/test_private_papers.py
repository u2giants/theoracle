"""#2047: one person's private papers never reach Oracle, whatever the email says.

Every paper here is made up.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest

from brain import decisions
from brain.intake import email_files, private_papers
from brain.intake.check_stored_files import run as check_stored
from brain.read import pipeline
from brain.read.pipeline import handle_read_source
from brain.visibility import (
    source_visible_sql,
    upsert_provider_source,
    written_from_visible_sql,
)

PAPERS = {
    "person_pay": "Payroll journal, week 12. Jane Sample: gross pay 1,000.00, net pay 800.00",
    "person_tax": "Form 1040 estimate for Jane and John Sample. Taxable income 90,000",
    "person_medical": "Patient: Jane Sample. Diagnosis: sprained wrist. Physician: Dr. Test",
    "person_retirement": "401(k) distribution election. Participant: Jane Sample. Lump sum",
    "person_employment": "Performance improvement plan. Employee: Jane Sample. Final warning",
    "person_identity": "Passport of Jane Sample, born 1 January 1980",
    "person_bank": "Direct deposit form for Jane Sample, routing number and account number",
    "login_details": "Mailbox of sample@example.com, to get in type made-up-77 at the prompt",
    "unsure": "Jane Sample 4,120.55 paid from account ending 11",
}
REPORTS = {
    "royalty": "Royalty report Q2: net sales 120,000.00, royalty rate 12%, due 14,400.00",
    "sales": "Sales by customer, May: Sample Stores 40,000 units",
    "audit": "Royalty audit report: findings on underreported sales of licensed goods",
}


MESSAGES = ("email", "teams_chat")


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
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, text: str, *,
    origin: str = "email", sha: str = "paper-sha",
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
        "'p/paper.txt', %s, 1, 'queued', %s, 'attachment') RETURNING id::text",
        (sha, origin),
    ).fetchone()[0]
    if origin in MESSAGES:
        db.execute(
            "INSERT INTO cmap.message_file (origin, message_ref, thread_key, file_ref, surface, "
            "name_key, sha256, status, source_id) VALUES (%s, 'm1', 't1', 'f1', 'attachment', "
            "'x.txt', 'paper-sha', 'ready', %s::uuid)",
            (origin, sid),
        )
    db.commit()
    handle_read_source({"id": None, "payload": {"source_id": sid}})
    return sid


def _check_of(db: Any, sid: str) -> tuple[Any, ...]:
    return db.execute(
        "SELECT file_check, file_check_version, file_check_at IS NOT NULL "
        "FROM cmap.source WHERE id = %s::uuid",
        (sid,),
    ).fetchone()


def _count(db: Any, table: str, column: str, sid: str) -> int:
    return db.execute(
        f"SELECT count(*) FROM cmap.{table} WHERE {column} = %s::uuid", (sid,)
    ).fetchone()[0]


@pytest.mark.parametrize("origin", MESSAGES)
@pytest.mark.parametrize("kind", PAPERS)
def test_a_private_paper_is_not_stored(
    db: Any,
    storage: Any,
    seen: list[str],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    origin: str,
) -> None:
    sid = _read(db, storage, monkeypatch, PAPERS[kind], origin=origin)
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
    assert _check_of(db, sid) == ("passed", private_papers.VERSION, True)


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


def test_a_private_clickup_file_is_closed_without_its_text(
    db: Any, storage: Any, seen: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """It stays, closed, so ClickUp is not asked for the same file again."""
    sid = _read(db, storage, monkeypatch, PAPERS["person_pay"], origin="clickup")
    assert len(seen) == 1 and _scope(db, sid) == CLOSED
    assert _count(db, "chunk", "source_id", sid) == 0
    report = _read(db, storage, monkeypatch, REPORTS["sales"], origin="clickup", sha="other")
    assert _check_of(db, report) == ("passed", private_papers.VERSION, True)


def test_other_sources_are_not_asked(
    db: Any, storage: Any, seen: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _read(db, storage, monkeypatch, PAPERS["person_pay"], origin="upload")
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
        ("SPRUCE P - 646-55-0100 F - 646-55-0101", False),
        ("Order 9123-45-67890, EIN 12-3456789", False),
    ],
)
def test_a_social_security_number_refuses_without_asking(
    seen: list[str], text: str, refused: bool
) -> None:
    said = private_papers.verdict(["Royalty report", text])
    assert said == (private_papers.IDENTITY if refused else private_papers.PASSED)
    assert len(seen) == (0 if refused else 1)


def test_a_carton_barcode_label_is_not_a_login(seen: list[str]) -> None:
    assert private_papers.verdict(["W0000001:00000000001"]) == private_papers.PASSED
    # The picture reader sometimes adds a digit (#2047).
    assert private_papers.verdict(["W0000001:000000000001"]) == private_papers.PASSED
    assert seen == []
    private_papers.verdict(["W0000001:00000000001", "Password: made-up"])
    assert len(seen) == 1


def test_an_unknown_answer_is_not_a_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        decisions, "post_decision", lambda *a, **k: {"answers": {"paper": {"choice": "?"}}}
    )
    with pytest.raises(private_papers.PrivateCheckUnavailableError):
        private_papers.verdict(["Sales report"])


def test_private_words_deep_in_a_long_file_are_shown_to_the_model() -> None:
    text = "ordinary line\n" * 5000 + "net pay of Jane Sample" + "\nordinary line" * 5000
    shown = private_papers.excerpt([text])
    assert "net pay of Jane Sample" in shown and len(shown) < 8000


def test_every_sheet_and_every_stretch_is_judged_by_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sheet with everybody's pay stood unseen between business sheets (#2047)."""
    asked: list[str] = []

    def ask(text: str, criteria: dict[str, str], instructions: str = "") -> str:
        asked.append(text)
        return private_papers.PAY if "Jane Sample" in text else private_papers.BUSINESS

    monkeypatch.setattr(private_papers, "_ask", ask)
    business = "| Printed canvas | 12x16 | 400 |\n" * 100
    pay = "| | Jane Sample | John Example |\n| 3/1 - 3/14 | 2,398.58 | 1,100.00 |"

    def judged(*sheets: str, kind: str = "sheet") -> str:
        parts = [(text, {kind: str(n)}) for n, text in enumerate(sheets)]
        return private_papers.verdict_on(private_papers.split_papers(parts))

    for kind in ("sheet", "page"):
        assert judged(business, business, kind=kind) == private_papers.PASSED
        assert judged(business, business, pay, business, kind=kind) == private_papers.PAY
    # Rows in the middle of one long sheet are shown too, whatever their words.
    asked.clear()
    rows = [f"| Item {n} | {n} |" for n in range(5000)]
    assert judged("\n".join(rows)) == private_papers.PASSED
    assert "| Item 25" in asked[0] and len(asked[0]) < 8000
    # Nearly empty sheets say nothing; one that cannot be read keeps the file from passing.
    assert judged(business, "| 0 |") == private_papers.PASSED
    assert judged(business, "~^ ¤¬ a§ " * 60) == private_papers.UNREADABLE
    # Too many parts to look at all of them: the file does not pass by itself.
    many = [business] * (private_papers.MAX_PARTS + 1)
    assert judged(*many) == private_papers.TOO_LONG not in private_papers.KEPT
    assert judged(*many, kind="range") == private_papers.PASSED  # a CSV is one sheet


def test_the_place_of_a_removed_password_is_not_a_login(monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[str] = []

    def answer(text: str, *a: Any, **k: Any) -> dict[str, Any]:
        shown.append(text)
        return {"answers": {"paper": {"choice": private_papers.BUSINESS}}}

    monkeypatch.setattr(decisions, "post_decision", answer)
    text = "Policy notice. Access code: [password removed]"
    assert private_papers.verdict([text]) == private_papers.PASSED
    assert "password" not in shown[0]


def test_the_end_of_a_long_form_is_shown_to_the_model() -> None:
    assert "Jane Sample" in private_papers.excerpt(["form text\n" * 5000 + "Jane Sample"])


@pytest.mark.parametrize(
    "text", ["", "| - |", "S", "Boo!", "! \"#$% &% ' ( #$% )*+,-./ 12 ;-#: )## a b c d e f <"]
)
def test_text_nobody_can_read_never_counts_as_passed(seen: list[str], text: str) -> None:
    assert private_papers.verdict([text]) == private_papers.UNREADABLE


def _scrambled(text: str) -> str:
    return "\n".join(text[i : i + 3][::-1] for i in range(0, len(text), 3))


SIX = (
    "person_pay", "person_tax", "person_medical", "person_identity", "login_details",
    "person_employment",
)
SHEET = "ASSETS PRODUCT PACKAGING STICKER " + "\x1b\x1a\x19" * 40


@pytest.mark.parametrize(
    ("text", "first", "second", "expected"),
    [
        *[(_scrambled(PAPERS[k]), "unreadable", "nothing_personal", "unreadable") for k in SIX],
        (SHEET, "unreadable", "business", "passed"),
        (SHEET, "unreadable", "person_pay", "person_pay"),
        (SHEET, "business", None, "passed"),
        (SHEET, "nothing_personal", None, "unreadable"),
        ("S 1 2", "unreadable", None, "unreadable"),
    ],
)
def test_enough_broken_text_is_asked_about_once_more(
    monkeypatch: pytest.MonkeyPatch, text: str, first: str, second: str | None, expected: str
) -> None:
    asked: list[tuple[str, Any]] = []

    def post(state: str, questions: dict[str, Any], **_: Any) -> dict[str, Any]:
        asked.append((state, questions["paper"]["criteria"]))
        return {"answers": {"paper": {"choice": first if len(asked) == 1 else second}}}

    monkeypatch.setattr(decisions, "post_decision", post)
    assert private_papers.verdict([text]) == expected
    assert len(asked) == (1 if second is None else 2)
    if second:
        assert "unreadable" not in asked[1][1] and "\x1b" not in asked[1][0]


@pytest.mark.parametrize(
    ("first", "again", "expected"),
    [
        ("business", "person_work_bill", "person_work_bill"),
        ("unreadable", "person_bank", "person_bank"),
        ("business", "business", "passed"),
        ("business", "unreadable", "passed"),
    ],
)
def test_broken_lines_do_not_hide_what_the_readable_lines_say(
    monkeypatch: pytest.MonkeyPatch, first: str, again: str, expected: str
) -> None:
    """The page is asked about once more without them; that can close it, never open it."""
    broken = "!\"#$%&' ()*+,-.( )/0%0/12\n&##. $!$#::*%.!8.:%$62"
    page = "Payee Jane Sample Architect\nAmount $5,000.00 inv 3\n| ??!! --- ??!!%% | 4 |"
    asked: list[str] = []

    def ask(text: str, criteria: dict[str, str], instructions: str = "") -> str:
        if criteria is private_papers.PAY_CRITERIA:
            return "business"
        asked.append(text)
        return again if len(asked) == 2 else first

    monkeypatch.setattr(private_papers, "_ask", ask)
    assert private_papers.verdict([f"{broken}\n{page}"]) == expected
    assert len(asked) == 2 and "$%&" in asked[0]
    assert "$%&" not in asked[1] and page in asked[1]
    if first == "business":
        asked.clear()
        assert private_papers.verdict([page]) == "passed"
        assert len(asked) == 1


# ------------------------------------------------------------- files already stored


def _stored(db: Any, text: str | None, n: int = 0, **cols: Any) -> str:
    """A file read before the check existed."""
    row = {
        "kind": "pdf", "title": f"f{n}", "storage_path": f"s/{n}", "sha256": f"sha-{n}",
        "bytes": 1, "read_state": "read", "origin": "email", "provider_item_type": "attachment",
        **cols,
    }
    sid = db.execute(
        f"INSERT INTO cmap.source ({', '.join(row)}) "
        f"VALUES ({', '.join(['%s'] * len(row))}) RETURNING id::text",
        list(row.values()),
    ).fetchone()[0]
    if text is not None:
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s::uuid, 0, '{}'::jsonb, %s, 5)",
            (sid, text),
        )
    db.commit()
    return sid


def _scope(db: Any, sid: str) -> tuple[Any, ...]:
    return db.execute(
        "SELECT visibility_scope, map_eligible, quarantine_reason, file_check "
        "FROM cmap.source WHERE id = %s::uuid",
        (sid,),
    ).fetchone()


CLOSED = ("restricted", False, "private_paper", "private")


def test_stored_files_are_counted_first_and_marked_only_when_asked(
    db: Any, seen: list[str]
) -> None:
    pay = _stored(db, PAPERS["person_pay"], 1)
    sales = _stored(db, REPORTS["sales"], 2, origin="teams_chat")
    broken = _stored(db, "! # $", 3)
    empty = _stored(db, None, 4)
    upload = _stored(db, PAPERS["person_pay"], 5, origin="upload")
    task_file = _stored(db, REPORTS["audit"], 6, origin="clickup")
    counts = {"person_pay": 1, "passed": 2, "unreadable": 1}
    assert check_stored(10, origin="clickup") == {"passed": 1}
    assert check_stored(10) == counts
    assert _scope(db, pay) == ("workspace", True, None, None)
    db.commit()
    assert check_stored(10, write=True) == counts
    assert _scope(db, pay) == CLOSED
    assert _count(db, "chunk", "source_id", pay) == 1  # so it can be opened again
    assert _check_of(db, sales) == ("passed", private_papers.VERSION, True)
    assert _scope(db, broken)[3] == "unreadable"
    assert _scope(db, empty)[3] is None and _scope(db, upload)[3] is None
    assert _scope(db, task_file)[3] == "passed"
    db.commit()
    assert check_stored(10, write=True) == {}
    # After the check has changed, the workbooks it kept are judged again, once.
    old = "UPDATE cmap.source SET file_check_version = '1', original_filename = %s WHERE id = %s"
    db.execute(old, ("May.XLSX", sales))
    db.execute(old, ("May.pdf", task_file))
    db.commit()
    assert check_stored(10, write=True, again="tables") == {"passed": 1}
    assert _check_of(db, sales)[1] == private_papers.VERSION
    assert _check_of(db, task_file)[1] == "1"
    db.commit()
    assert check_stored(10, write=True, again="tables") == {}
    assert check_stored(10, again="all") == {"passed": 1}


def test_a_long_sheet_with_a_staff_name_beside_amounts_is_listed(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model sees only places of a long sheet, so a person looks at such a file."""
    monkeypatch.setattr(
        private_papers, "_ask", lambda text, *a: "person_pay" if "Bonus" in text else "business"
    )
    db.execute(
        "INSERT INTO cmap.intake_roster (employee_id, email, display_name, origins, active) "
        "VALUES (gen_random_uuid(), 'jane@example.com', 'Jane Sample', '{email}', true)"
    )
    db.execute(
        "INSERT INTO cmap.party (identity_key, display_name, side) "
        "VALUES ('old@example.com', 'Omar Former', 'internal')"
    )
    filler = "\n".join(f"| Mug {n} | blue |" for n in range(400))
    long = f"{filler}\n| Sample, Jane | 7/5 | 1,250.00 |\n| Omar Former | $75 |\n| Jane Sample | Tuesday |\n{filler}x"
    ids = [
        _stored(db, text, n, original_filename="a.xlsx", file_check="passed", file_check_version="1")
        for n, text in enumerate(
            [long, "| Jane Sample | 1,250.00 |", filler + filler, "| Bonus | 1,250.00 |"]
        )
    ]
    found: list[tuple[str, str]] = []
    look = lambda *row: found.append(row)  # noqa: E731
    assert check_stored(10, again="tables", look=look) == {"passed": 3, "person_pay": 1}
    assert sorted(found) == sorted(
        [
            (ids[0], "look at, 2 rows with staff names and amounts"),
            (ids[3], "would close, person_pay"),
        ]
    )


def test_a_new_check_keeps_the_mark_of_a_file_someone_looked_at(
    db: Any, storage: Any, seen: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _read(db, storage, monkeypatch, "! # $ 1", origin="clickup")
    db.execute("UPDATE cmap.source SET file_check_version = 'hand' WHERE id = %s::uuid", (sid,))
    db.commit()
    handle_read_source({"id": None, "payload": {"source_id": sid}})
    assert check_stored(10, write=True) == {}
    private_papers.settle(sid, private_papers.PASSED)
    assert _check_of(db, sid)[:2] == ("unreadable", "hand")


def test_a_file_a_person_passed_is_not_judged_again(
    db: Any, storage: Any, seen: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _read(db, storage, monkeypatch, REPORTS["sales"])
    db.execute("UPDATE cmap.source SET file_check_version = 'hand' WHERE id = %s::uuid", (sid,))
    db.commit()
    seen.clear()
    storage.upload("p/paper.txt", PAPERS["unsure"].encode(), "text/plain")
    handle_read_source({"id": None, "payload": {"source_id": sid}})
    assert check_stored(10, write=True) == {}
    assert seen == [] and _check_of(db, sid) == ("passed", "hand", True)


@pytest.mark.parametrize("step", ["classify_extract", "relations", "decisions"])
@pytest.mark.parametrize("origin", private_papers.CHECKED_ORIGINS)
def test_a_waiting_file_is_checked_before_its_text_is_used(
    db: Any, seen: list[str], monkeypatch: pytest.MonkeyPatch, step: str, origin: str
) -> None:
    from brain.extract.decisions import extract_source
    from brain.extract.flat import handle_classify_extract
    from brain.extract.relations import handle_relations

    monkeypatch.setattr(email_files, "may_read", lambda source_id: True)
    sid = _stored(db, PAPERS["person_medical"], origin=origin)
    job = {"id": None, "payload": {"source_id": sid}}
    for _ in range(2):  # the answer is kept, not asked for again
        if step == "decisions":
            assert extract_source(sid) == {"skipped": True}
        else:
            {"classify_extract": handle_classify_extract, "relations": handle_relations}[step](job)
    assert len(seen) == 1
    assert _scope(db, sid) == CLOSED
    assert db.execute("SELECT count(*) FROM cmap.extraction").fetchone() == (0,)


@pytest.mark.parametrize("by_hand", [True, False])
@pytest.mark.parametrize("retracted", [True, False])
def test_the_same_file_in_a_new_message_stays_closed(
    db: Any, seen: list[str], by_hand: bool, retracted: bool
) -> None:
    sid = _stored(
        db, PAPERS["person_pay"], origin="email", provider_workspace_id="w", provider_item_id="old"
    )
    if by_hand:  # closed before the check kept its answer
        db.execute(
            "UPDATE cmap.source SET visibility_scope = 'restricted', map_eligible = false, "
            "quarantine_reason = 'private_paper' WHERE id = %s::uuid",
            (sid,),
        )
    else:
        db.commit()
        private_papers.settle(sid, "person_pay")
    if retracted:
        db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s::uuid", (sid,))
    for origin, item in (("email", "new"), ("teams_chat", "chat"), ("email", "new")):
        _, found = upsert_provider_source(
            db, origin=origin, workspace_id="w", item_type="attachment", provider_id=item,
            provider_version="1", kind="pdf", title="again", original_filename="a.pdf",
            storage_path="s/0", sha256="sha-0", size_bytes=1,
        )
        assert found == sid
        assert _scope(db, sid)[:3] == CLOSED[:3]


# --------------------------------------------------------------------- the switch


def _switch(db: Any, on: bool) -> None:
    db.execute("UPDATE cmap.worker_setting SET hide_unchecked_files = %s", (on,))
    db.commit()


def _shown(db: Any, rule: str, params: list[Any]) -> set[str]:
    rows = db.execute(f"SELECT s.title FROM cmap.source s WHERE {rule}", params).fetchall()
    return {row[0] for row in rows}


def test_the_switch_hides_files_that_did_not_pass_and_brings_them_back(db: Any) -> None:
    from brain.db import LIVE_SOURCE_SQL

    assert db.execute("SELECT hide_unchecked_files FROM cmap.worker_setting").fetchone() == (False,)
    made = {
        "mail sheet": {"kind": "xlsx"},
        "mail unreadable": {"file_check": "unreadable"},
        "chat picture": {"origin": "teams_chat", "kind": "image"},
        "chat pdf": {"origin": "teams_chat"},
        "mail passed": {"file_check": "passed"},
        "chat passed": {"origin": "teams_chat", "file_check": "passed"},
        "chat sheet": {"origin": "teams_chat", "kind": "xlsx"},
        "mail itself": {"kind": "transcript", "provider_item_type": None},
        "chat sheet unreadable": {
            "origin": "teams_chat", "kind": "xlsx", "file_check": "unreadable",
        },
        "task file": {"origin": "clickup"},
        "task file unreadable": {"origin": "clickup", "file_check": "unreadable"},
        "task file looked at": {
            "origin": "clickup", "file_check": "unreadable", "file_check_version": "hand",
        },
        "upload": {"origin": None, "provider_item_type": None},
    }
    ids = [
        _stored(db, None, n, **{"title": title, **cols})
        for n, (title, cols) in enumerate(made.items())
    ]
    private = _stored(db, PAPERS["person_pay"], 99, title="private")
    private_papers.settle(private, "person_pay")
    hidden = {
        "mail sheet", "mail unreadable", "chat picture", "chat pdf",
        "chat sheet unreadable", "task file unreadable",
    }
    report_sql, report_params = written_from_visible_sql("r")
    report = f"SELECT {report_sql} FROM (SELECT %s::uuid[] AS source_ids) r"
    jobs = db.execute("SELECT count(*) FROM cmap.job").fetchone()
    staff = "00000000-0000-4000-8000-0000000000b1"
    try:
        for on, expected in ((False, set(made)), (True, set(made) - hidden), (False, set(made))):
            _switch(db, on)
            assert _shown(db, *source_visible_sql("s")) == expected
            assert _shown(db, *source_visible_sql("s", staff)) == expected
            assert _shown(db, LIVE_SOURCE_SQL, []) == expected
            # Stored reports are not blanked, and nothing is queued to be rewritten.
            assert db.execute(report, [*report_params, ids]).fetchone() == (True,)
            assert db.execute("SELECT count(*) FROM cmap.job").fetchone() == jobs
    finally:
        db.rollback()
        _switch(db, False)


def test_an_expense_form_with_a_salary_is_closed_without_asking(monkeypatch: Any) -> None:
    """Owner ruling Q126: the form reads as a business paper, but shows one person's pay."""
    asked: list[Any] = []

    def ask(text: str, criteria: dict[str, str], instructions: str = "") -> str:
        if criteria is private_papers.PAY_CRITERIA:
            return private_papers.BUSINESS
        asked.append(text)
        return private_papers.BUSINESS

    monkeypatch.setattr(private_papers, "_ask", ask)
    form = (
        "| From: Sampletown |  |  |  |\n|  | Month-Year | G/L Acct | USD amount |\n"
        "| Salary-Licensed |  | 10000-000-SY00-00 | {} |\n"
        "| Expenses-Licensed |  | 10000-000-TV00-00 | 120.5 |"
    )
    assert private_papers.verdict([form.format("1,234.5")]) == private_papers.PAY
    assert not asked
    # The empty form, and a company budget with one line for wages, are business papers.
    budget = "| Budget | 2026 |\n| --- | --- |\n| Salary and burden | 500000 |\n| Rent | 90000 |"
    for text in (form.format(""), budget):
        assert private_papers.verdict([text]) == private_papers.PASSED
    assert len(asked) == 2


def test_a_record_list_with_a_persons_commission_is_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A system export has no table, and its field names join the pay word to another."""
    asked: list[str] = []

    def ask(text: str, criteria: dict[str, str], instructions: str = "") -> str:
        asked.append(instructions)
        return private_papers.BUSINESS

    monkeypatch.setattr(private_papers, "_ask", ask)
    record = '{{\r\n "salesPersonCode": "001",\r\n "commissionPerc": {},\r\n "firstName": "Jane"\r\n}}'
    xml = "<employeeId>7</employeeId><BaseSalary>90,000</BaseSalary>"
    for text in (record.format("1.5"), record.format('".5"'), record.format("0.50"), xml):
        assert private_papers.verdict([text]) == private_papers.PAY
    assert not asked
    # Nobody's pay: no amount, or a customer's terms in ordinary words.
    for text in (record.format("0"), record.format('""'), record.format("0.00"),
                 "Sales person name: J. Sample. Broker commission: 5"):
        assert private_papers.verdict([text]) == private_papers.PASSED
    # A company's rate, also with a contact's name, and a table: the check asks about pay.
    agent = '{"agentName": "Sample Trading", "commissionPerc": 5.5, "firstName": "Jane"}'
    for text in (agent, "customerDesc, commissionPerc1\nSample Stores, 3.25"):
        asked.clear()
        assert private_papers.verdict([text]) == private_papers.PASSED
        assert private_papers.PAY_QUESTION in asked
    # A customer export with an empty commission column shows nobody's pay.
    empty = "| customerDesc | salesPersonCode1 | commissionPerc1 |\n| Sample Stores | 001 |  |"
    assert private_papers.verdict([empty]) == private_papers.PASSED


def test_one_persons_pay_inside_a_business_account_closes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Q126: one line for all wages stays; a line with a named person's pay does not."""
    asked: list[str] = []

    def ask(text: str, criteria: dict[str, str], instructions: str = "") -> str:
        if criteria is not private_papers.PAY_CRITERIA:
            return private_papers.BUSINESS
        asked.append(text)
        return private_papers.PAY if "sample" in text.lower() else private_papers.BUSINESS

    monkeypatch.setattr(private_papers, "_ask", ask)
    rent = "\n".join(f"| Rent {n} | {n}000 |" for n in range(200))
    company = f"{rent}\n| Total salary | 500000 |"
    person = f"{rent}\n| WIRE TO JANE SAMPLE REF SALARY MAY | 4,120.55 |\n{rent}"
    assert private_papers.verdict([company]) == private_papers.PASSED
    assert private_papers.verdict([company, person]) == private_papers.PAY
    # A word without any amount near it is not asked about, and no question is long.
    before = len(asked)
    assert private_papers.verdict(["Salary\nOffice rent"]) == private_papers.PASSED
    assert len(asked) == before and max(map(len, asked)) < 8000
    # Sometimes only the name of the file says what the amounts are.
    sheet = "| Example Stores | 40,000.00 | 1,200.00 |"
    assert private_papers.verdict([sheet]) == private_papers.PASSED
    assert private_papers.verdict([sheet], "Sample_Commission_May.xlsx") == private_papers.PAY
    # The name can also hold just the person, whose payments the table lists.
    paid = "| Invoice No | Date | Amount |\n| 008 | 2025-01-15 | 1,000.00 |"
    assert private_papers.verdict([paid], "Factory 2025.xlsx") == private_papers.PASSED
    assert private_papers.verdict([paid], "Jane_Sample_2025.xlsx") == private_papers.PAY
    assert asked[-1].startswith("FILE NAME: Jane Sample 2025.xlsx\n|")
    # Inside a ZIP both names are shown: the ZIP's and the inner file's.
    inner = {"archive_member": "Paid/Jane_Sample_2025.xlsx", "sheet": "A"}
    papers = private_papers.split_papers([(paid, inner)])
    assert private_papers.verdict_on(papers, "Files.zip") == private_papers.PAY
    assert asked[-1].startswith("FILE NAME: Files.zip\nFILE NAME: Paid/Jane Sample 2025.xlsx\n|")
    papers = private_papers.split_papers([(paid, inner | {"archive_member": "Factory.xlsx"})])
    assert private_papers.verdict_on(papers, "Files.zip") == private_papers.PASSED
    # Or the name of the sheet, when it holds only names, dates and amounts.
    rows = "| | Jane Sample | John Example |\n| 3/1 - 3/14 | 2,398.58 | 1,100.00 |"
    papers = private_papers.split_papers([(company, {"sheet": "A"}), (rows, {"sheet": "Employees"})])
    assert private_papers.verdict_on(papers) == private_papers.PAY
    assert asked[-1].startswith("SHEET NAME: Employees")
    # And a table is asked about even when no word in it or on it speaks of pay.
    papers = private_papers.split_papers([(company, {"sheet": "A"}), (rows, {"sheet": "Sheet7"})])
    assert private_papers.verdict_on(papers) == private_papers.PAY
    # Or the name of one file inside a ZIP.
    for name, found in (("Sample_Commission.xlsx", private_papers.PAY), ("a.xlsx", "passed")):
        parts = [(company, {"sheet": "Year"}), (sheet, {"archive_member": name})]
        papers = private_papers.split_papers(parts)
        assert private_papers.verdict_on(papers, "May.zip") == found


def test_a_refused_file_stays_out_until_an_email_allows_it(db: Any) -> None:
    """Owner ruling Q66: old passages of a refused file are not used for answers."""
    from brain.db import LIVE_SOURCE_SQL

    refused = {"read_state": "skipped", "read_error": email_files.SKIPPED}
    passed = {"file_check": "passed"}
    ids = [
        _stored(db, REPORTS["sales"], 1, title="refused", **refused, **passed),
        _stored(db, REPORTS["audit"], 2, title="allowed", **passed),
        _stored(db, None, 3, title="failed", read_state="failed", read_error="x", **passed),
    ]
    everything = {"refused", "allowed", "failed"}
    report_sql, report_params = written_from_visible_sql("r")
    report = f"SELECT {report_sql} FROM (SELECT %s::uuid[] AS source_ids) r"

    def shown() -> set[str]:
        assert _shown(db, LIVE_SOURCE_SQL, []) == _shown(db, *source_visible_sql("s"))
        return _shown(db, LIVE_SOURCE_SQL, [])

    assert shown() == everything  # off until it is switched on
    db.execute("UPDATE cmap.worker_setting SET hide_refused_files = true")  # rolled back
    assert shown() == everything - {"refused"}
    # Code that builds or keeps stored text does not change with the switch.
    assert _shown(db, *source_visible_sql("s", unchecked_files=True)) == everything
    assert db.execute(report, [*report_params, ids]).fetchone() == (True,)
    db.execute(
        "UPDATE cmap.source SET read_state = 'read', read_error = NULL WHERE id = %s::uuid",
        (ids[0],),
    )
    assert shown() == everything


# Functions that read documents without the shared rule, and why that is right.
# A new one belongs here only if it shows and quotes nothing from a file.
WITHOUT_RULE = {
    "answer/answer.py": {
        "_lexical_arms", "_named_document_hits", "_select_chunks", "_select_operational",
        "_quotes_for", "_indexed_rules",  # these six take the rule from _retrieval_filters
        "_origin_passage_ids",  # ids only; the search on them applies the rule
        "_code_spread",  # how many passages hold a code, a number only (cost of searching it)
        "_load_reports",  # which department reports exist; reports stay visible
        "_write_trace",  # keeps a record of an answer
        "_name_only_sure_writers",  # only removes a name from a quote already shown
    },
    "api/colab.py": {"colab_status"},  # counts
    "api/decisions.py": {"distinct_decisions_sql"},  # the caller passes the rule
    "api/functions.py": {"set_source_functions"},  # an administrator's change
    "api/map.py": {
        "_entity_search_sql",  # the caller passes the rule
        "get_function_cards",  # stored report text only; reads sources just to hide it
    },
    "api/mcp_capabilities.py": {"get_process_flow"},  # provenance() applies the rule
    "api/sources.py": {
        "ingest_source_transaction", "delete_source", "update_source_authority",
        "reread_all_sources", "reread_source", "backfill_dates", "_outdated_uploads",
        "retry_partial_extractions",  # an administrator's changes
        "sources_health",  # counts
    },
}
RULES = {"source_visible_sql", "written_from_visible_sql", "LIVE_SOURCE_SQL"}
READS_FILES = re.compile(r"\b(?:FROM|JOIN)\s+cmap\.(?:source|chunk)\b", re.IGNORECASE)


def test_every_serving_route_uses_the_shared_rule() -> None:
    root = Path(private_papers.__file__).parents[1]
    without: dict[str, set[str]] = {}
    for path in [p for part in ("answer", "api", "recommend") for p in root.glob(f"{part}/*.py")]:
        for func in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            nodes = list(ast.walk(func))
            text = " ".join(
                n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)
            )
            names = {n.id for n in nodes if isinstance(n, ast.Name)}
            if READS_FILES.search(text) and not names & RULES:
                without.setdefault(path.relative_to(root).as_posix(), set()).add(func.name)
    assert without == WITHOUT_RULE


def test_a_private_paper_inside_a_zip_refuses_the_zip(
    db: Any, storage: Any, seen: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each paper is judged by itself: a long report beside it must not hide it (#2426)."""
    from brain.read.chunk import Chunk

    hidden = "Jane Sample 4,120.55 paid from account ending 11"
    chunks = [
        Chunk(text=text, locator={"archive_member": member}, token_count=5)
        for member, text in [
            ("sales.xlsx", REPORTS["sales"] + " units" * 2000),
            ("scan.pdf", hidden),
            ("audit.pdf", REPORTS["audit"] + " goods" * 2000),
        ]
    ]
    monkeypatch.setattr(pipeline, "read_chunks", lambda *a, **k: chunks)
    sid = _read(db, storage, monkeypatch, "zip")
    assert [hidden in text for text in seen] == [False, True]
    assert _count(db, "source", "id", sid) == 0


def test_each_paper_of_a_stored_zip_is_judged(db: Any, seen: list[str]) -> None:
    sid = _stored(db, REPORTS["sales"])
    db.execute("UPDATE cmap.chunk SET locator = '{\"archive_member\": \"a.xlsx\"}'")
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s::uuid, 1, '{\"archive_member\": \"b.pdf\"}', %s, 5)",
        (sid, PAPERS["person_pay"]),
    )
    db.commit()
    assert private_papers.stored_verdict(sid) == "person_pay"
    assert len(seen) == 2


def test_a_stored_password_is_closed_without_asking_the_model(
    db: Any, seen: list[str]
) -> None:
    """#2441: files stored before the credential check existed."""
    sid = _stored(db, "Portal notes\nPassword: made-up-77-x")
    assert check_stored(10, write=True) == {"login_details": 1}
    assert _scope(db, sid) == CLOSED and seen == []
