"""#768 Step 5.5: department-scoped eval approvers (owner ruling).

Only the department's designated approver may approve, retire or change an
approved question; being an admin is not enough. Synthetic fixtures only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.db import run_sql

ADMIN_ID = "00000000-0000-4000-8000-0000000000a1"
EMPLOYEE_ID = "00000000-0000-4000-8000-0000000000b1"
POINTS = ["first point", "second point", "third point"]
SQL_050 = (
    Path(__file__).resolve().parents[1]
    / "brain"
    / "sql"
    / "050_hybrid_lexical_and_trace.sql"
)


def _function(db: Any, key: str) -> str:
    row = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES (%s, %s) RETURNING id::text",
        (key, f"Dept {key}"),
    ).fetchone()
    db.commit()
    return str(row[0])


def _approver(
    db: Any, function_id: str, employee: str, division: str | None, default: bool
) -> None:
    db.execute(
        "INSERT INTO cmap.eval_approver (function_id, division, employee_id, is_default) "
        "VALUES (%s, %s, %s, %s)",
        (function_id, division, employee, default),
    )
    db.commit()


def _question(db: Any, function_id: str | None, division: str | None = None) -> str:
    row = db.execute(
        "INSERT INTO cmap.eval_question (question, expected_points, "
        "expected_source_titles, author, function_id, division) "
        "VALUES (%s, %s, '{}', 'test', %s, %s) RETURNING id::text",
        (f"Synthetic question {uuid4()}?", POINTS, function_id, division),
    ).fetchone()
    db.commit()
    return str(row[0])


def _approve(client: Any, qid: str, headers: dict[str, str]) -> Any:
    return client.post(f"/eval/questions/{qid}/approve", headers=headers)


def test_designated_approver_can_approve_own_department(
    client: Any, db: Any, user_headers: dict[str, str]
) -> None:
    dept = _function(db, "dept-a")
    _approver(db, dept, EMPLOYEE_ID, None, True)
    qid = _question(db, dept)
    response = _approve(client, qid, user_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["approved_at"] is not None
    assert body["approved_by"] == EMPLOYEE_ID
    # The approver may also edit and retire their approved question.
    edited = client.put(
        f"/eval/questions/{qid}",
        json={"question": "Edited synthetic question?", "expected_points": POINTS},
        headers=user_headers,
    )
    assert edited.status_code == 200, edited.text
    assert (
        client.post(f"/eval/questions/{qid}/retire", headers=user_headers).status_code
        == 200
    )


def test_admin_who_is_not_approver_is_refused(
    client: Any, db: Any, admin_headers: dict[str, str]
) -> None:
    dept = _function(db, "dept-b")
    _approver(db, dept, EMPLOYEE_ID, None, True)
    qid = _question(db, dept)
    assert _approve(client, qid, admin_headers).status_code == 403
    db.execute(
        "UPDATE cmap.eval_question SET approved_at = now(), approved_by = %s "
        "WHERE id = %s",
        (EMPLOYEE_ID, qid),
    )
    db.commit()
    assert (
        client.post(f"/eval/questions/{qid}/retire", headers=admin_headers).status_code
        == 403
    )
    assert (
        client.put(
            f"/eval/questions/{qid}",
            json={"question": "Changed?", "expected_points": POINTS},
            headers=admin_headers,
        ).status_code
        == 403
    )
    assert client.delete(f"/eval/questions/{qid}", headers=admin_headers).status_code == 403


def test_other_department_approver_is_refused(
    client: Any, db: Any, user_headers: dict[str, str]
) -> None:
    mine = _function(db, "dept-c")
    other = _function(db, "dept-d")
    _approver(db, mine, EMPLOYEE_ID, None, True)
    _approver(db, other, ADMIN_ID, None, True)
    qid = _question(db, other)
    assert _approve(client, qid, user_headers).status_code == 403


def test_unscoped_question_cannot_be_approved(
    client: Any, db: Any, admin_headers: dict[str, str], user_headers: dict[str, str]
) -> None:
    dept = _function(db, "dept-e")
    _approver(db, dept, EMPLOYEE_ID, None, True)
    qid = _question(db, None)
    for headers in (admin_headers, user_headers):
        response = _approve(client, qid, headers)
        assert response.status_code == 409
        assert "split" in response.json()["detail"]


def test_multi_division_question_goes_to_default_approver(
    client: Any, db: Any, admin_headers: dict[str, str], user_headers: dict[str, str]
) -> None:
    dept = _function(db, "dept-f")
    _approver(db, dept, ADMIN_ID, "Division One", False)
    _approver(db, dept, EMPLOYEE_ID, None, True)
    # No division (spans several) -> default approver, not split.
    spanning = _question(db, dept, None)
    assert _approve(client, spanning, admin_headers).status_code == 403
    assert _approve(client, spanning, user_headers).status_code == 200
    # A division without its own row also goes to the default.
    unlisted = _question(db, dept, "Division Two")
    assert _approve(client, unlisted, user_headers).status_code == 200
    # The division's own approver wins for that division.
    own = _question(db, dept, "Division One")
    assert _approve(client, own, user_headers).status_code == 403
    assert _approve(client, own, admin_headers).status_code == 200
    assert set(client.get("/eval/me", headers=user_headers).json()["question_ids"]) == {
        spanning, unlisted
    }


def test_department_without_approver_has_no_approved_questions(
    client: Any, db: Any, admin_headers: dict[str, str]
) -> None:
    dept = _function(db, "dept-g")
    qid = _question(db, dept)
    response = _approve(client, qid, admin_headers)
    assert response.status_code == 409
    assert response.json()["detail"] == "no approver set for this department"
    row = db.execute(
        "SELECT approved_at FROM cmap.eval_question WHERE id = %s", (qid,)
    ).fetchone()
    assert row[0] is None
    listed = client.get("/eval/approvers", headers=admin_headers).json()
    entry = next(d for d in listed["departments"] if d["function_id"] == dept)
    assert entry["approvers"] == []


def test_legacy_approvals_without_approver_are_reset(db: Any) -> None:
    dept = _function(db, "dept-h")
    retired = _function(db, "retired-h")
    db.execute("UPDATE cmap.function SET active = false WHERE id = %s", (retired,))
    unassigned = _question(db, None)
    db.execute(
        "UPDATE cmap.eval_question SET function = %s WHERE id = %s",
        (["retired-h"], unassigned),
    )
    legacy, approved_at = db.execute(
        "INSERT INTO cmap.eval_question (question, expected_points, "
        "expected_source_titles, author, approved_at, function) "
        "VALUES ('Legacy approved?', %s, '{}', 'seed', now(), %s) RETURNING id::text, approved_at",
        (POINTS, ["dept-h"]),
    ).fetchone()
    several = db.execute(
        "INSERT INTO cmap.eval_question (question, expected_points, "
        "expected_source_titles, author, function) "
        "VALUES ('Two departments?', %s, '{}', 'seed', %s) RETURNING id::text",
        (POINTS, ["dept-h", "other"]),
    ).fetchone()[0]
    kept = _question(db, dept)
    db.execute(
        "UPDATE cmap.eval_question SET approved_at = now(), approved_by = %s "
        "WHERE id = %s",
        (EMPLOYEE_ID, kept),
    )
    db.commit()
    run_sql(SQL_050)
    run_sql(SQL_050)
    assert db.execute(
        "SELECT legacy_approved_at FROM cmap.eval_question WHERE id = %s", (legacy,)
    ).fetchone()[0] == approved_at
    rows = dict(
        (r[0], r[1:])
        for r in db.execute(
            "SELECT id::text, approved_at, function_id::text FROM cmap.eval_question"
        ).fetchall()
    )
    assert rows[legacy] == (None, dept)  # reset, and scoped from its one function
    assert rows[unassigned][1] is None  # reruns cannot assign a retired department
    assert rows[several][1] is None  # several functions stay unscoped
    assert rows[kept][0] is not None  # an approval with an approver survives


def test_put_approvers_replaces_rows_and_needs_one_default(
    client: Any, db: Any, admin_headers: dict[str, str], user_headers: dict[str, str]
) -> None:
    dept = _function(db, "dept-i")
    body = {
        "function_id": dept,
        "rows": [
            {"division": "North", "employee_id": ADMIN_ID},
            {"division": None, "employee_id": EMPLOYEE_ID, "is_default": True},
        ],
    }
    assert client.put("/eval/approvers", json=body, headers=user_headers).status_code == 403
    assert client.put("/eval/approvers", json=body, headers=admin_headers).status_code == 200
    no_default = {"function_id": dept, "rows": [{"employee_id": ADMIN_ID}]}
    assert (
        client.put("/eval/approvers", json=no_default, headers=admin_headers).status_code
        == 400
    )
    count = db.execute(
        "SELECT count(*) FROM cmap.eval_approver WHERE function_id = %s", (dept,)
    ).fetchone()[0]
    assert count == 2


@pytest.mark.parametrize("path", ["/eval/approvers"])
def test_approver_list_is_admin_only(
    path: str, client: Any, user_headers: dict[str, str]
) -> None:
    assert client.get(path).status_code == 401
    assert client.get(path, headers=user_headers).status_code == 403


def test_scoped_default_refused_before_replace() -> None:
    from fastapi import HTTPException

    from brain.api.deps import User
    from brain.api.eval import ApproverRow, ApproversBody, put_approvers

    row = ApproverRow(division="North", employee_id=ADMIN_ID, is_default=True)
    body = ApproversBody(function_id=str(uuid4()), rows=[row])
    with pytest.raises(HTTPException) as exc:
        put_approvers(body, User(ADMIN_ID, ADMIN_ID, True))
    assert exc.value.status_code == 400
