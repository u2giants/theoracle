"""Unit tests for the Teams transcript sweep (no live Graph or ScaleDown calls)."""

from __future__ import annotations

import base64
import json
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from flow_seed import source

from brain import llm
from brain.config import get_settings
from brain.meetings import sweep

VTT = """WEBVTT

1
00:00:01.000 --> 00:00:03.000
<v Jessica Cortazar>Maria meets the buyer.</v>

2
00:00:03.000 --> 00:00:05.000
<v Jessica Cortazar>Then I assign a designer.</v>

3
00:00:05.000 --> 00:00:06.000
<v Albert Hazan>Okay.</v>
"""


def test_vtt_lines_merge_same_speaker() -> None:
    text, speakers = sweep.vtt_to_lines(VTT)
    assert text == (
        "Jessica Cortazar: Maria meets the buyer. Then I assign a designer.\n"
        "Albert Hazan: Okay."
    )
    assert speakers == ["Jessica Cortazar", "Albert Hazan"]


def test_vtt_without_voice_tags_keeps_text() -> None:
    text, speakers = sweep.vtt_to_lines(
        "WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.000\nHello there\n"
    )
    assert text == "Hello there"
    assert speakers == []


def test_title_names_kind_date_and_first_speakers() -> None:
    start = datetime(2026, 11, 24, 17, 53, tzinfo=UTC)
    assert sweep._title("call", start, ["A", "B", "C", "D", "E"]) == (
        "Teams call — 2026-11-24 — A, B, C +2"
    )


def test_queue_noop_when_graph_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "AZURE_TENANT_ID",
        "AZURE_GRAPH_CLIENT_ID",
        "AZURE_GRAPH_CLIENT_SECRET",
    ):
        monkeypatch.delenv(key, raising=False)
    assert sweep.maybe_queue_meeting_sweep() is False


class _Resp:
    def __init__(self, status: int, body: dict) -> None:
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self) -> dict:
        return self._body


def test_summarize_parses_flat_seat_json(monkeypatch: pytest.MonkeyPatch) -> None:
    content = json.dumps({"summary": "The team agreed who approves designs and when."})
    sent: dict = {}

    def fake_post(payload: dict, **_kw: object) -> dict:
        sent.update(payload)
        return {"choices": [{"message": {"content": content}}]}

    monkeypatch.setattr(sweep, "stage_model", lambda *_a: "z-ai/glm-5.3-flash")
    monkeypatch.setattr(llm, "post_chat_with_rescue", fake_post)
    assert sweep.summarize("x" * 100_000, get_settings()) == (
        "The team agreed who approves designs and when."
    )
    assert sent["model"] == "z-ai/glm-5.3-flash"
    assert len(sent["messages"][1]["content"]) == sweep.SUMMARY_INPUT_CHARS


def test_summarize_rejects_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    content = json.dumps({"summary": ""})
    monkeypatch.setattr(sweep, "stage_model", lambda *_a: "z-ai/glm-5.3-flash")
    monkeypatch.setattr(
        llm,
        "post_chat_with_rescue",
        lambda *_a, **_kw: {"choices": [{"message": {"content": content}}]},
    )
    with pytest.raises(RuntimeError):
        sweep.summarize("text", get_settings())


def test_meetings_api_admin_only_and_hides_text(client, db, admin_headers, user_headers) -> None:  # type: ignore[no-untyped-def]
    db.execute(
        "INSERT INTO cmap.transcript_candidate (external_ref, source_kind, title, raw_text, "
        "summary) VALUES ('t-api-1', 'graph', 'Teams call', 'secret words', 'A summary.')"
    )
    db.commit()
    assert client.get("/meetings").status_code == 401
    assert client.get("/meetings", headers=user_headers).status_code == 403
    r = client.get("/meetings", headers=admin_headers)
    assert r.status_code == 200
    row = next(x for x in r.json() if x["title"] == "Teams call")
    assert row["summary"] is None, "nothing is shown before the private-talk check"
    assert "raw_text" not in row and "secret words" not in json.dumps(row)


class _VttResp:
    def __init__(self, text: str) -> None:
        self.text = text


def _http_status_error(status: int, url: str = "https://graph.example/test") -> httpx.HTTPStatusError:
    req = httpx.Request("GET", url)
    resp = httpx.Response(status, request=req)
    return httpx.HTTPStatusError(f"status {status}", request=req, response=resp)


def _clear_candidates(db: Any) -> None:
    db.execute("DELETE FROM cmap.transcript_candidate")
    db.commit()


def _configure_graph_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_TENANT_ID", "tenant-1")
    monkeypatch.setenv("AZURE_GRAPH_CLIENT_ID", "client-1")
    monkeypatch.setenv("AZURE_GRAPH_CLIENT_SECRET", "secret-1")


@pytest.mark.parametrize("status", [400, 403, 404])
def test_transcript_refs_skips_expected_http_statuses(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    def fake_pages(_client: httpx.Client, url: str, params: dict | None = None) -> list[dict]:
        del params
        if "onlineMeetings" in url:
            raise _http_status_error(status, url)
        return [{"id": "call-1"}]

    monkeypatch.setattr(sweep, "graph_pages", fake_pages)
    with httpx.Client() as client:
        refs = sweep.transcript_refs(client, "user-1")
    assert refs == [{"id": "call-1", "_kind": "call"}]


def test_transcript_refs_tags_meetings_and_reraises_unexpected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_ok(_client: httpx.Client, url: str, params: dict | None = None) -> list[dict]:
        del params
        if "onlineMeetings" in url:
            return [{"id": "mtg-1"}]
        raise _http_status_error(403, url)

    monkeypatch.setattr(sweep, "graph_pages", fake_ok)
    with httpx.Client() as client:
        assert sweep.transcript_refs(client, "user-1") == [{"id": "mtg-1", "_kind": "meeting"}]

    def fake_500(_client: httpx.Client, url: str, params: dict | None = None) -> list[dict]:
        del params
        raise _http_status_error(500, url)

    monkeypatch.setattr(sweep, "graph_pages", fake_500)
    with httpx.Client() as client:
        with pytest.raises(httpx.HTTPStatusError):
            sweep.transcript_refs(client, "user-1")


def test_run_sweep_dedup_and_single_user_cap(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_candidates(db)
    db.execute(
        "INSERT INTO cmap.transcript_candidate (external_ref, source_kind, title, raw_text, state) "
        "VALUES ('known-1', 'graph', 'Already known', 'existing', 'new')"
    )
    db.commit()

    users = [
        {"id": "u-disabled", "displayName": "Disabled", "accountEnabled": False},
        {"id": "u-1", "displayName": "Alice", "accountEnabled": True},
        {"id": "u-2", "displayName": "Bob", "accountEnabled": True},
    ]
    refs_by_user = {
        "u-1": [
            {"id": "known-1", "transcriptContentUrl": "https://graph/known-1", "_kind": "meeting"},
            {"id": "no-url", "_kind": "meeting"},
            {
                "id": "new-1",
                "transcriptContentUrl": "https://graph/new-1",
                "createdDateTime": "2026-11-24T10:00:00Z",
                "_kind": "meeting",
            },
            {
                "id": "new-2",
                "transcriptContentUrl": "https://graph/new-2",
                "createdDateTime": "2026-11-24T11:00:00Z",
                "_kind": "call",
            },
            {
                "id": "new-3",
                "transcriptContentUrl": "https://graph/new-3",
                "createdDateTime": "2026-11-24T12:00:00Z",
                "_kind": "call",
            },
        ],
        "u-2": [
            {
                "id": "new-4",
                "transcriptContentUrl": "https://graph/new-4",
                "_kind": "meeting",
            }
        ],
    }
    downloaded: list[str] = []

    monkeypatch.setattr(sweep, "MAX_NEW_PER_RUN", 2)
    monkeypatch.setattr(sweep, "graph_token", lambda: "tok")
    monkeypatch.setattr(
        sweep,
        "graph_pages",
        lambda _client, url, params=None: iter(users) if url.endswith("/users") else iter([]),
    )
    monkeypatch.setattr(
        sweep,
        "transcript_refs",
        lambda _client, uid: refs_by_user.get(uid, []),
    )

    def fake_get_retry(_client: httpx.Client, url: str, **kw: object) -> _VttResp:
        del kw
        downloaded.append(url)
        return _VttResp(VTT)

    monkeypatch.setattr(sweep, "get_retry", fake_get_retry)
    monkeypatch.setattr(
        sweep, "summarize_pending", lambda _cfg: {"summarized": 0, "summary_failed": 0}
    )

    counts = sweep.run_sweep(get_settings())
    assert counts["users"] == 1
    assert counts["new"] == 2
    assert counts["failed"] == 0
    assert downloaded == ["https://graph/new-1", "https://graph/new-2"]

    stored = {
        r[0]
        for r in db.execute("SELECT external_ref FROM cmap.transcript_candidate").fetchall()
    }
    assert stored == {"known-1", "new-1", "new-2"}

    # Subsequent sweep deduplicates already stored rows and downloads nothing.
    downloaded.clear()
    monkeypatch.setattr(sweep, "MAX_NEW_PER_RUN", 10)
    refs_by_user["u-1"] = refs_by_user["u-1"][:4]
    refs_by_user["u-2"] = []
    counts2 = sweep.run_sweep(get_settings())
    assert counts2["new"] == 0
    assert downloaded == []


def test_run_sweep_retries_failed_vtt_download(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_candidates(db)
    users = [{"id": "u-1", "displayName": "Alice", "accountEnabled": True}]
    refs = [
        {
            "id": "ref-fail",
            "transcriptContentUrl": "https://graph/fail",
            "createdDateTime": "2026-11-24T10:00:00Z",
            "_kind": "meeting",
        },
        {
            "id": "ref-ok",
            "transcriptContentUrl": "https://graph/ok",
            "createdDateTime": "2026-11-24T11:00:00Z",
            "_kind": "call",
        },
    ]

    monkeypatch.setattr(sweep, "graph_token", lambda: "tok")
    monkeypatch.setattr(
        sweep,
        "graph_pages",
        lambda _client, url, params=None: iter(users) if url.endswith("/users") else iter([]),
    )
    monkeypatch.setattr(sweep, "transcript_refs", lambda _client, _uid: refs)
    monkeypatch.setattr(sweep, "summarize", lambda _text, _cfg: "Concise meeting summary.")

    fail_first = True
    requested: list[str] = []

    def fake_get_retry(_client: httpx.Client, url: str, **kw: object) -> _VttResp:
        del kw
        requested.append(url)
        if fail_first and url.endswith("/fail"):
            raise httpx.ReadTimeout("timed out")
        return _VttResp(VTT)

    monkeypatch.setattr(sweep, "get_retry", fake_get_retry)

    first = sweep.run_sweep(get_settings())
    assert first["new"] == 2
    assert first["failed"] == 1
    assert first["summarized"] == 0, "only a checked call is summarized"

    row = db.execute(
        "SELECT state, raw_text, error, summary FROM cmap.transcript_candidate "
        "WHERE external_ref = 'ref-fail'"
    ).fetchone()
    assert row is not None
    assert row[0] == "failed"
    assert row[1] == ""
    assert "timed out" in (row[2] or "")
    assert row[3] is None

    # Second sweep retries only the failed row (ref-ok is already known) and summarizes it.
    fail_first = False
    requested.clear()
    second = sweep.run_sweep(get_settings())
    assert second["new"] == 1
    assert second["failed"] == 0
    assert second["summarized"] == 0
    assert requested == ["https://graph/fail"]

    retried = db.execute(
        "SELECT state, raw_text, error, summary, participants "
        "FROM cmap.transcript_candidate WHERE external_ref = 'ref-fail'"
    ).fetchone()
    assert retried is not None
    assert retried[0] == "new"
    assert "Jessica Cortazar:" in retried[1]
    assert retried[2] is None
    assert retried[3] is None
    assert retried[4] == [{"name": "Jessica Cortazar"}, {"name": "Albert Hazan"}]


def test_only_what_oracle_kept_is_summarized_and_failures_go_last(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_candidates(db)
    for ref, kept, state, tried in (
        ("s-ok", "Alice: hello", "ingested", None),
        ("s-err", "Bob: fail me", "ingested", None),
        ("s-new", None, "new", None),
        ("s-left-out", None, "skipped", None),
        ("s-recent", "Dave: just tried", "ingested", "5 minutes"),
        ("s-old", "Eve: retry me", "ingested", "7 hours"),
    ):
        source_id = source(db, ref, "transcript") if kept else None
        for ordinal, text in enumerate(kept.split(": ") if kept else []):
            db.execute(
                "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
                "VALUES (%s, %s, '{}'::jsonb, %s, 5)",
                (source_id, ordinal, text),
            )
        db.execute(
            "INSERT INTO cmap.transcript_candidate (external_ref, source_kind, title, raw_text, "
            "state, source_id, summarized_at) "
            "VALUES (%s, 'graph', 't', 'Private words', %s, %s, now() - %s::interval)",
            (ref, state, source_id, tried),
        )
    db.commit()

    seen_texts: list[str] = []

    def fake_summarize(text: str, _cfg: Any) -> str:
        seen_texts.append(text)
        if "fail me" in text:
            raise RuntimeError("boom")
        return "Clean meeting summary."

    # Verify SQL retry order deterministically; concurrency is tested separately below.
    monkeypatch.setattr(sweep, "SUMMARY_THREADS", 1)
    monkeypatch.setattr(sweep, "summarize", fake_summarize)
    result = sweep.summarize_pending(get_settings())
    assert result == {"summarized": 3, "summary_failed": 1}
    # The text Oracle kept, in order; never the call as it was said.
    assert set(seen_texts[:2]) == {"Alice\nhello", "Bob\nfail me"}
    assert seen_texts[2:] == ["Eve\nretry me", "Dave\njust tried"]

    rows = {
        r[0]: r[1:]
        for r in db.execute(
            "SELECT external_ref, summary, summary_error, summarized_at "
            "FROM cmap.transcript_candidate"
        ).fetchall()
    }
    assert rows["s-ok"][0] == "Clean meeting summary."
    assert rows["s-ok"][1] is None
    assert rows["s-ok"][2] is not None

    assert rows["s-err"][0] is None
    assert rows["s-err"][1] == "boom"
    assert rows["s-err"][2] is not None

    assert rows["s-new"] == rows["s-left-out"] == (None, None, None)
    assert rows["s-recent"][0] == "Clean meeting summary."
    assert rows["s-old"][0] == "Clean meeting summary."
    assert rows["s-old"][1] is None


def test_summarize_pending_runs_in_parallel_without_holding_db(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_candidates(db)
    for i in range(4):
        ref = f"par-{i}"
        source_id = source(db, ref, "transcript")
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, '{}'::jsonb, %s, 5)",
            (source_id, f"Meeting {i} content"),
        )
        db.execute(
            "INSERT INTO cmap.transcript_candidate (external_ref, source_kind, title, raw_text, "
            "state, source_id) VALUES (%s, 'graph', 't', 'raw', 'ingested', %s)",
            (ref, source_id),
        )
    db.commit()

    real_pool = sweep.get_pool(get_settings())
    active_conns = 0
    conn_lock = threading.Lock()
    conns_seen_in_summarize: list[int] = []
    barrier = threading.Barrier(4, timeout=5.0)

    class _TrackedPool:
        @contextmanager
        def connection(self) -> Any:
            nonlocal active_conns
            with conn_lock:
                active_conns += 1
            try:
                with real_pool.connection() as conn:
                    yield conn
            finally:
                with conn_lock:
                    active_conns -= 1

    def fake_summarize(text: str, _cfg: Any) -> str:
        with conn_lock:
            conns_seen_in_summarize.append(active_conns)
        barrier.wait()
        if "Meeting 2" in text:
            raise RuntimeError("summary boom")
        return f"Summary for {text}"

    monkeypatch.setattr(sweep, "get_pool", lambda _cfg=None: _TrackedPool())
    monkeypatch.setattr(sweep, "summarize", fake_summarize)
    assert sweep.summarize_pending(get_settings()) == {"summarized": 3, "summary_failed": 1}
    assert conns_seen_in_summarize == [0, 0, 0, 0]
    rows = {
        r[0]: r[1:]
        for r in db.execute(
            "SELECT external_ref, summary, summary_error FROM cmap.transcript_candidate"
        ).fetchall()
    }
    assert rows["par-0"] == ("Summary for Meeting 0 content", None)
    assert rows["par-1"] == ("Summary for Meeting 1 content", None)
    assert rows["par-2"] == (None, "summary boom")
    assert rows["par-3"] == ("Summary for Meeting 3 content", None)


def test_summarize_pending_preserves_background_pricing_context(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_candidates(db)
    for i in range(2):
        ref = f"ctx-{i}"
        source_id = source(db, ref, "transcript")
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, '{}'::jsonb, %s, 5)",
            (source_id, f"Context meeting {i}"),
        )
        db.execute(
            "INSERT INTO cmap.transcript_candidate (external_ref, source_kind, title, raw_text, "
            "state, source_id) VALUES (%s, 'graph', 't', 'raw', 'ingested', %s)",
            (ref, source_id),
        )
    db.commit()

    seen: list[bool] = []
    lock = threading.Lock()
    barrier = threading.Barrier(2, timeout=5.0)

    def fake_summarize(_text: str, _cfg: Any) -> str:
        barrier.wait()
        with lock:
            seen.append(llm.is_background())
        return "Summary with context."

    monkeypatch.setattr(sweep, "summarize", fake_summarize)
    assert llm.is_background() is False
    with llm.background_pricing():
        assert sweep.summarize_pending(get_settings()) == {"summarized": 2, "summary_failed": 0}
    assert seen == [True, True]
    assert llm.is_background() is False


def test_maybe_queue_meeting_sweep_single_enqueue_and_dedup(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_graph_env(monkeypatch)

    assert sweep.maybe_queue_meeting_sweep(get_settings()) is True
    assert sweep.maybe_queue_meeting_sweep(get_settings()) is False

    jobs = db.execute(
        "SELECT id, state FROM cmap.job WHERE kind = 'meeting_sweep'"
    ).fetchall()
    assert len(jobs) == 1
    assert jobs[0][1] == "queued"

    # Running job still blocks queueing another sweep.
    db.execute(
        "UPDATE cmap.job SET state = 'running', started_at = now() - interval '26 minutes' "
        "WHERE id = %s",
        (jobs[0][0],),
    )
    db.commit()
    assert sweep.maybe_queue_meeting_sweep(get_settings()) is False

    # One that has just finished still blocks queueing.
    db.execute(
        "UPDATE cmap.job SET state = 'done', finished_at = now(), "
        "started_at = now() - interval '20 minutes' WHERE id = %s",
        (jobs[0][0],),
    )
    db.commit()
    assert sweep.maybe_queue_meeting_sweep(get_settings()) is False

    # A long sweep that just finished has already spent its interval processing.
    db.execute(
        "UPDATE cmap.job SET started_at = now() - interval '26 minutes' WHERE id = %s",
        (jobs[0][0],),
    )
    db.commit()
    assert sweep.maybe_queue_meeting_sweep(get_settings()) is True
    total = db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'meeting_sweep'"
    ).fetchone()[0]
    assert total == 2


def _token(roles: list[str]) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"roles": roles}).encode()).decode()
    return f"h.{body.rstrip('=')}.s"


def test_run_sweep_fails_loudly_without_transcript_permission(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#593: a lost permission reported success from 2026-12-14 on."""
    _clear_candidates(db)
    assert sweep.missing_roles("tok") == []
    assert sweep.missing_roles(_token(list(sweep.REQUIRED_ROLES))) == []

    users = [{"id": "u-1", "displayName": "Alice", "accountEnabled": True}]

    def fake_pages(_client: httpx.Client, url: str, params: dict | None = None) -> list[dict]:
        del params
        if url.endswith("/users"):
            return users
        raise _http_status_error(403, url)

    monkeypatch.setattr(sweep, "graph_pages", fake_pages)
    monkeypatch.setattr(sweep, "graph_token", lambda: _token(["Mail.Read"]))
    monkeypatch.setattr(
        sweep, "summarize_pending", lambda _cfg: {"summarized": 0, "summary_failed": 0}
    )
    with pytest.raises(RuntimeError, match="OnlineMeetingTranscript.Read.All"):
        sweep.run_sweep(get_settings())


def test_recall_transcript_is_listed_not_ingested(
    client: Any, db: Any, admin_headers: dict[str, str]
) -> None:
    """A service call (Recall) lands on the meetings list once and adds no source."""
    _clear_candidates(db)
    service = {"x-brain-token": admin_headers["x-brain-token"]}
    text = json.dumps(
        [
            {
                "participant": {"name": "Jessica Cortazar"},
                "words": [
                    {
                        "text": "Maria",
                        "start_timestamp": {
                            "relative": 4.2,
                            "absolute": "2026-12-01T15:00:04.200Z",
                        },
                    },
                    {"text": "meets the buyer."},
                ],
            }
        ]
    )
    body = {"text": text, "title": "Teams meeting transcript"}
    before = db.execute("SELECT count(*) FROM cmap.source").fetchone()[0]
    first = client.post("/sources/transcript", headers=service, json=body)
    second = client.post("/sources/transcript", headers=service, json=body)
    assert first.status_code == 200, first.text
    assert first.json()["duplicate"] is False
    assert second.json()["duplicate"] is True
    rows = db.execute(
        "SELECT source_kind, state, participants, raw_text FROM cmap.transcript_candidate"
    ).fetchall()
    assert rows == [
        ("recall", "new", [{"name": "Jessica Cortazar"}], "Jessica Cortazar: Maria meets the buyer.")
    ]
    assert db.execute("SELECT count(*) FROM cmap.source").fetchone()[0] == before

    # The real start time orders the list; without one, the arrival time does.
    db.execute(
        "INSERT INTO cmap.transcript_candidate (external_ref, source_kind, title, raw_text, "
        "meeting_at) VALUES ('older', 'graph', 'Older', 'x', '2026-11-30T15:00:00Z')"
    )
    db.commit()
    undated = {"text": "Albert Hazan: Okay.", "title": "No time given"}
    assert client.post("/sources/transcript", headers=service, json=undated).status_code == 200
    listed = client.get("/meetings", headers=admin_headers).json()
    assert [r["title"] for r in listed] == ["No time given", "Teams meeting transcript", "Older"]
    assert datetime.fromisoformat(listed[1]["meeting_at"]) == datetime(
        2026, 12, 1, 15, 0, 4, 200000, tzinfo=UTC
    )
