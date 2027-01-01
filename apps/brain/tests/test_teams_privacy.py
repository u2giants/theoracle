"""Teams files and chats: used in every answer, read by nobody (#2080, Q65)."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from map_seed import _contradiction_source, seed_contradictions

from brain import disagreement_read as cx
from brain import mail_privacy
from brain.mail_privacy import redact_mail
from brain.visibility import source_visible_sql

FILE = "Zebra pricing plan.xlsx"
FILE_TITLE = f"Teams attachment: {FILE}"
CHAT_TITLE = "Zebra planning chat"
FILE_TEXT = "Jordan Lee owns the sample sign-off."
OPEN_TEXT = "Ilona owns the sample sign-off, not Jordan."
OPEN_TITLE = "Zebra handbook"


@pytest.fixture()
def teams(db: Any) -> dict[str, str]:
    """A Teams file and an ordinary document that disagree, plus a Teams chat."""
    ids = {"entity": seed_contradictions(db)["contradiction_entity_id"]}
    ids["file"] = db.execute(
        "UPDATE cmap.source SET origin = 'teams_chat', provider_item_type = 'attachment', "
        "title = %s, original_filename = %s WHERE title = 'Ownership memo' RETURNING id::text",
        (FILE_TITLE, FILE),
    ).fetchone()[0]
    ids["open"] = db.execute(
        "UPDATE cmap.source SET title = %s, original_filename = %s "
        "WHERE title = 'Team standup notes' RETURNING id::text",
        (OPEN_TITLE, FILE),
    ).fetchone()[0]
    ids["chat"] = _contradiction_source(db, CHAT_TITLE, "2026-01-11")
    db.execute(
        "UPDATE cmap.source SET origin = 'teams_chat', sha256 = 'sha-chat', "
        "storage_path = 'x/chat' WHERE id = %s",
        (ids["chat"],),
    )
    # The Brain's own wording of a statement is shown; only the quote is raw.
    db.execute(
        "UPDATE cmap.relation r SET description = 'Jordan is the owner' "
        "FROM cmap.chunk c WHERE c.id = r.chunk_id AND c.source_id = %s",
        (ids["file"],),
    )
    ids["chunk"] = db.execute(
        "SELECT id::text FROM cmap.chunk WHERE source_id = %s", (ids["file"],)
    ).fetchone()[0]
    db.commit()
    return ids


@pytest.mark.parametrize("who", ["user_headers", "admin_headers"])
def test_no_page_shows_a_teams_file_or_chat(
    who: str,
    teams: dict[str, str],
    client: TestClient,
    request: pytest.FixtureRequest,
) -> None:
    headers = request.getfixturevalue(who)

    def get(path: str) -> Any:
        response = client.get(path, headers=headers)
        assert response.status_code == 200, (path, response.text)
        return response.json()

    page = get(f"/sources/{teams['file']}/chunks")
    assert page["source"]["raw_withheld"] is True
    assert page["chunks"] and all("text" not in c and "locator" not in c for c in page["chunks"])

    listed = {s["id"]: s for s in get("/sources")["sources"]}
    entity = get(f"/entities/{teams['entity']}")
    conflicts = get("/contradictions")
    found = get("/search?q=zebra")
    for body in (page, listed[teams["file"]], listed[teams["chat"]], entity, conflicts, found):
        text = json.dumps(body)
        assert FILE_TITLE not in text and CHAT_TITLE not in text and FILE_TEXT not in text
    assert "original_filename" not in listed[teams["file"]]

    # The ordinary document stays readable, even under the same file name.
    assert [s["title"] for s in found["sources"]] == [OPEN_TITLE]
    assert listed[teams["open"]]["title"] == OPEN_TITLE
    assert listed[teams["open"]]["original_filename"] == FILE
    assert get(f"/sources/{teams['open']}/chunks")["chunks"][0]["text"] == OPEN_TEXT
    assert OPEN_TEXT in json.dumps(conflicts)
    (conflict,) = [c for c in entity["contradictions"] if c["status"] == "open"]
    assert {conflict[f"source_{s}_title"] for s in "ab"} == {
        "Teams file or chat",
        OPEN_TITLE,
    }


def test_answers_use_a_teams_file_without_quoting_or_naming_it(
    teams: dict[str, str], db: Any
) -> None:
    sql, params = source_visible_sql("s", None)
    usable = db.execute(
        f"SELECT count(*) FROM cmap.source s WHERE s.id = ANY(%s::uuid[]) AND {sql}",
        [[teams["file"], teams["chat"]], *params],
    ).fetchone()[0]
    assert usable == 2
    out = redact_mail(
        db,
        {
            "answer_md": f"Jordan signs off, per {FILE.upper()} [1].",
            "citations": [
                {"source_id": teams["file"], "chunk_id": teams["chunk"], "quote": FILE_TEXT,
                 "title": FILE_TITLE, "locator": {"sheet": "Zebra"}},
                {"source_id": teams["open"], "quote": f"see {FILE}", "title": OPEN_TITLE},
            ],
        },
    )
    assert out["answer_md"] == "Jordan signs off, per a file [1]."
    assert out["citations"][0] == {
        "source_id": teams["file"],
        "chunk_id": teams["chunk"],
        "reference": {"system": "teams_chat"},
        "raw_withheld": True,
    }
    assert out["citations"][1]["quote"] == f"see {FILE}"


def test_disagreement_lines_name_only_the_system(teams: dict[str, str], db: Any) -> None:
    (line,) = cx.disagreement_lines(db, [teams["entity"]])
    assert line.endswith(f"(Teams file or chat vs {OPEN_TITLE})")


def test_a_long_page_is_checked_in_short_lookups(teams: dict[str, str], db: Any) -> None:
    """Thousands of ids in one lookup made the live conflicts page fail."""

    class Recorder:
        sizes: list[int] = []

        def execute(self, sql: str, params: Any) -> Any:
            self.sizes += [len(ids) for ids in params]
            return db.execute(sql, params)

    rows = [{"id": str(uuid4()), "summary": "x"} for _ in range(1200)]
    # Its own id is a statement's, so it is not looked up as a source or passage.
    rows += [{"id": str(uuid4()), "source_id": teams["open"], "quote": "q"}] * 2
    rows += [{"source_id": teams["file"], "quote": FILE_TEXT}]
    rows += [{"id": teams["chunk"], "text": FILE_TEXT}, {"id": teams["chat"], "title": "t"}]
    out = redact_mail(Recorder(), {"rows": rows})["rows"]
    assert [bool(r.get("raw_withheld")) for r in out] == [False] * 1202 + [True] * 3
    assert FILE_TEXT not in json.dumps(out)
    assert max(Recorder.sizes) <= 500
    # 1200 plain ids, the chat, the passage id and the two named sources; one passage.
    assert sum(Recorder.sizes) - 2 == 1200 + 4 + 1


def test_policy_title_of_a_decision_is_withheld(teams: dict[str, str], db: Any) -> None:
    out = redact_mail(
        db,
        {"id": "d", "source_id": teams["open"], "quote": "q",
         "policy_source_id": teams["file"], "policy_title": FILE_TITLE},
    )
    assert (out["quote"], out["policy_title"]) == ("q", "Teams file or chat")


def test_eval_question_hides_teams_titles_and_an_edit_keeps_them(
    teams: dict[str, str], db: Any, client: TestClient, admin_headers: dict[str, str]
) -> None:
    body = {
        "question": "Synthetic zebra question?",
        "expected_points": ["a", "b", "c"],
        "expected_source_titles": [OPEN_TITLE, FILE_TITLE],
    }
    key = client.post("/eval/questions", json=body, headers=admin_headers).json()["id"]
    listed = client.get("/eval/questions", headers=admin_headers).json()["questions"]
    shown = next(q for q in listed if q["id"] == key)
    assert shown["expected_source_titles"] == [OPEN_TITLE]
    saved = client.put(
        f"/eval/questions/{key}",
        json={**body, "expected_source_titles": [OPEN_TITLE]},
        headers=admin_headers,
    )
    assert saved.status_code == 200
    stored = db.execute(
        "SELECT expected_source_titles FROM cmap.eval_question WHERE id = %s", (key,)
    ).fetchone()[0]
    assert stored == [OPEN_TITLE, FILE_TITLE]


def test_a_long_page_is_checked_in_groups(
    teams: dict[str, str], db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1920: thousands of ids in one read passed the time limit; none may be missed."""
    monkeypatch.setattr(mail_privacy, "_ID_BATCH", 1)
    ids = {teams["file"], teams["chat"], teams["open"], str(uuid4()), "not an id"}
    sources, chunks = mail_privacy.withheld_ids(db, ids, {teams["chunk"], str(uuid4())})
    assert set(sources) == {teams["file"], teams["chat"]}
    assert set(chunks) == {teams["chunk"]}
    assert mail_privacy.withheld_ids(db, set(), set()) == ({}, {})


def test_the_disagreements_page_reads_all_names_at_once(
    teams: dict[str, str], db: Any
) -> None:
    conn = MagicMock(wraps=db)
    rows = cx.list_rows(conn)
    assert rows and rows[0]["entities"]
    # The rows, their names, and the other documents that say the same (#3256).
    assert conn.execute.call_count == 3


def test_the_real_conflicts_can_be_read_without_the_history(
    teams: dict[str, str], db: Any
) -> None:
    """#1920: the page shows the few conflicts before the long history is read."""
    everything = cx.list_rows(db)
    conflicts = cx.list_rows(db, timeline=False)
    history = cx.list_rows(db, timeline=True)
    assert {r["kind"] for r in history} == {"changed_over_time"}
    assert conflicts and "changed_over_time" not in {r["kind"] for r in conflicts}
    assert {r["id"] for r in everything} == {r["id"] for r in [*conflicts, *history]}
    assert len(everything) == len(conflicts) + len(history)
