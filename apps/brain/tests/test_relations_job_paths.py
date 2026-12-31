"""Every path a message-relations job can take, pinned end to end (#2108).

``test_relations.py`` checks what is learned. These tests check the running of
the job: which model calls are made and in what order, when each passage is
saved, how the AI-call counter moves, and that every borrowed ("sibling") job
ends finished or back in the queue. The model is a script; the database is real.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest
from conftest import fake_embeddings
from psycopg.types.json import Json

from brain.config import get_settings
from brain.extract import relations as rel
from brain.llm_batch import FLEX_DEADLINE_ERROR, BatchError, BatchItem, BatchResult

NO_CREDIT = 'flex HTTP 429: {"error": {"code": "credit_balance_exhausted"}}'
UNREADABLE = "unreadable reply"
# Long enough that two passages never share one window.
FILLER = " and the team talked about the weather" * 200


def _payload(label: str, count: int = 1) -> dict[str, Any]:
    quote = f"Approve spec {label}."
    return {
        "relations": [
            {
                "from": "x1",
                "to": "x2",
                "type": "APPLIES_TO",
                "description": quote,
                "stance": "report",
                "confidence": 0.9,
                "quote": quote,
            }
        ]
        * count,
        "new_mentions": [
            {"key": "x1", "type": "Decision", "name": f"dec {label}", "quote": quote},
            {"key": "x2", "type": "Artifact", "name": f"spec {label}", "quote": quote},
        ],
    }


def _round_of(prompt: str) -> int:
    loaders = (
        rel.load_message_relations_prompt,
        rel.load_message_relations_audit_prompt,
        rel.load_message_relations_gate_prompt,
    )
    for number, load in enumerate(loaders, 1):
        if prompt.startswith(load().split("{{", 1)[0]):
            return number
    raise AssertionError("not a message-relations prompt")


def _label_of(prompt: str) -> str:
    found = re.search(r"Approve spec (\w+)\.", prompt)
    assert found
    return found.group(1)


class Job:
    """One primary source, optional siblings, a scripted model and an event log."""

    def __init__(self, db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.db = db
        self.patch = monkeypatch
        self.events: list[str] = []
        self.source_ids: list[str] = []
        self.job_ids: list[Any] = []
        self.labels: dict[str, str] = {}
        # Relations the audit round returns per passage; over 25 makes slices.
        self.audited: dict[str, int] = {}
        self.round_error: dict[int, Exception] = {}
        # (round, passage, slice) -> error text of that batch reply, else None.
        self.batch_error: Callable[[int, str, int], str | None] = lambda *_a: None
        # Error text of every one-by-one call, else None.
        self.call_error: str | None = None
        self._spy()
        monkeypatch.setattr(rel, "run_flex", self._flex)
        monkeypatch.setattr(rel, "_post_chat", self._chat)

    def _spy(self) -> None:
        real_write = rel._write_result
        real_finish = rel.finish_source
        real_settle = rel._finish_sibling_job

        def write(result: Any, *args: Any) -> None:
            real_write(result, *args)
            self.events.append(f"write {self.labels[result.chunk_id]}")

        def finish(source_id: str, **kwargs: Any) -> str | None:
            state = real_finish(source_id, **kwargs)
            self.events.append(f"source {self.source_ids.index(source_id)} {state}")
            return state

        def settle(job_id: Any, *, requeue: bool = False) -> None:
            real_settle(job_id, requeue=requeue)
            how = "requeued" if requeue else "done"
            self.events.append(f"sibling {self.job_ids.index(job_id)} {how}")

        self.patch.setattr(rel, "_write_result", write)
        self.patch.setattr(rel, "finish_source", finish)
        self.patch.setattr(rel, "_finish_sibling_job", settle)

    def add(self, labels: str) -> None:
        """Queue one source with one window per letter; the first is the primary."""
        index = len(self.source_ids)
        source_id = self.db.execute(
            "INSERT INTO cmap.source "
            "(kind, title, storage_path, sha256, bytes, origin, read_state) "
            "VALUES ('transcript', %s, %s, %s, 30, 'teams', 'extracting') "
            "RETURNING id::text",
            (f"Thread {index}", f"cmap/paths/{index}", f"sha-paths-{index}"),
        ).fetchone()[0]
        for ordinal, label in enumerate(labels):
            chunk_id = self.db.execute(
                "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
                "VALUES (%s, %s, %s, %s, 10) RETURNING id::text",
                (
                    source_id,
                    ordinal,
                    Json({"turn": ordinal}),
                    f"Alex: Approve spec {label}.{FILLER}",
                ),
            ).fetchone()[0]
            self.labels[chunk_id] = label
        self.job_ids.append(
            self.db.execute(
                "INSERT INTO cmap.job (kind, payload, state, attempts, created_at) "
                "VALUES ('relations', %s, %s, %s, now() + make_interval(secs => %s)) "
                "RETURNING id",
                (
                    Json({"source_id": source_id}),
                    "queued" if index else "running",
                    0 if index else 1,
                    index,
                ),
            ).fetchone()[0]
        )
        self.source_ids.append(source_id)
        self.db.commit()

    def reread(self, index: int) -> None:
        """Replace a source's passages, as a new read of it does."""
        source_id = self.source_ids[index]
        self.db.execute("DELETE FROM cmap.chunk WHERE source_id = %s", (source_id,))
        self.db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, '{}'::jsonb, 'Alex: something newer.', 10)",
            (source_id,),
        )
        self.db.commit()

    def run(self) -> None:
        rel.handle_relations(
            {"id": self.job_ids[0], "payload": {"source_id": self.source_ids[0]}}
        )

    # --- the scripted model ---

    def _flex(
        self, model: str, items: list[BatchItem], **_kw: Any
    ) -> dict[str, BatchResult]:
        del model
        number = _round_of(items[0].prompt)
        names: list[str] = []
        out: dict[str, BatchResult] = {}
        for item in items:
            assert _round_of(item.prompt) == number
            chunk_id, _sep, part = item.custom_id.partition("__s")
            label = self.labels[chunk_id]
            assert label == _label_of(item.prompt)
            names.append(label + (f"/{int(part)}" if part else ""))
            error = self.batch_error(number, label, int(part or 0))
            out[item.custom_id] = BatchResult(
                custom_id=item.custom_id,
                status="error" if error else "ok",
                payload=None if error else self._reply(number, label),
                error=error,
                usage={"total_tokens": 10},
            )
        self.events.append(f"round {number}: {' '.join(names)}")
        if number in self.round_error:
            raise self.round_error[number]
        return out

    def _chat(self, messages: list[dict[str, Any]], *_a: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        number, label = _round_of(prompt), _label_of(prompt)
        self.events.append(f"call {number}: {label}")
        if self.call_error:
            raise rel.RelationsError(self.call_error)
        content = json.dumps(self._reply(number, label))
        return {"choices": [{"message": {"content": content}}]}

    def _reply(self, number: int, label: str) -> dict[str, Any]:
        return _payload(label, self.audited.get(label, 1) if number == 2 else 1)

    # --- what the job left behind ---

    def _rows(self, query: str, params: tuple[Any, ...] = ()) -> list[Any]:
        rows = self.db.execute(query, params).fetchall()
        self.db.commit()
        return rows

    def jobs(self) -> list[tuple[str, int]]:
        """``(state, attempts)`` of each seeded job."""
        found = {row[0]: row[1:] for row in self._rows("SELECT id, state, attempts FROM cmap.job")}
        return [found[job_id] for job_id in self.job_ids]

    def sources(self) -> list[str]:
        found = dict(self._rows("SELECT id::text, read_state FROM cmap.source"))
        return [found[source_id] for source_id in self.source_ids]

    def usage(self) -> dict[str, int]:
        rows = self._rows(
            "SELECT payload->'usage' FROM cmap.job WHERE id = %s", (self.job_ids[0],)
        )
        return rows[0][0] or {}

    def calls(self) -> int:
        """The AI-call counter as the job recorded it."""
        return self.usage().get("frontier_calls", 0)

    def learned(self) -> str:
        """The passage of every stored relation, one letter each."""
        rows = self._rows("SELECT chunk_id::text FROM cmap.relation")
        return "".join(sorted(self.labels[row[0]] for row in rows))

    def failures(self) -> dict[str, str]:
        rows = self._rows(
            "SELECT chunk_id::text, error FROM cmap.extraction WHERE error IS NOT NULL"
        )
        return {self.labels[chunk_id]: error for chunk_id, error in rows}

    def rounds(self) -> list[str]:
        return [event for event in self.events if event.startswith("round")]

    def of(self, label: str) -> list[str]:
        """One passage's own events; threads mix passages, never one passage's order."""
        return [
            event
            for event in self.events
            if event.startswith(("call", "write")) and event.endswith(f" {label}")
        ]


@pytest.fixture()
def job(db: Any, monkeypatch: pytest.MonkeyPatch):
    fake_embeddings(monkeypatch)
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier")
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "openai-direct/gpt-6-luna")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-paths")
    monkeypatch.setattr(
        "brain.seats.shared_model_routes", lambda _: {"gpt-6-luna": "openai-direct"}
    )
    monkeypatch.setenv("BRAIN_RELATIONS_FLEX", "true")
    monkeypatch.setattr(rel.read_state, "BACKOFF_SECONDS", 0)
    get_settings.cache_clear()
    scripted = Job(db, monkeypatch)
    yield scripted
    get_settings.cache_clear()
    settled = [event.split()[1] for event in scripted.events if "sibling" in event]
    assert len(settled) == len(set(settled)), "a sibling is settled exactly once"


@pytest.fixture()
def backup(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second provider that takes over when the direct account has no credit."""
    monkeypatch.setenv("STRAITLY_API_KEY", "sk-test-backup")
    monkeypatch.setattr(
        "brain.seats.shared_model_fallbacks",
        lambda _: {"gpt-6-luna": "straitly-direct"},
    )
    get_settings.cache_clear()


def _limit(monkeypatch: pytest.MonkeyPatch, calls: int) -> None:
    monkeypatch.setenv("BRAIN_MAX_FRONTIER_CALLS_PER_JOB", str(calls))
    get_settings.cache_clear()


def _one_by_one(label: str) -> list[str]:
    return [f"call {number}: {label}" for number in (1, 2, 3)] + [f"write {label}"]


# --- the three rounds ---


def test_all_rounds_succeed(job: Job) -> None:
    job.add("ab")
    job.audited["b"] = 60
    job.run()
    assert job.events == [
        "round 1: a b",
        "round 2: a b",
        "round 3: a/0 b/0 b/1 b/2",
        "write a",
        "write b",
        "source 0 read",
    ]
    assert job.calls() == 2 + 2 + 4
    assert job.usage()["batch_rounds"] == 3
    assert job.usage()["frontier_tokens"] == 80
    assert job.learned() == "ab"
    assert job.failures() == {}
    queued = job._rows("SELECT state FROM cmap.job WHERE kind = 'resolve'")
    assert queued == [("queued",)]


def test_nothing_audited_skips_the_gate(job: Job) -> None:
    job.add("ab")
    job.audited["b"] = 0
    job.run()
    assert job.rounds() == ["round 1: a b", "round 2: a b", "round 3: a/0"]
    assert job.events[-3:] == ["write a", "write b", "source 0 read"]
    assert job.calls() == 5
    assert job.learned() == "a"


@pytest.mark.parametrize(("number", "before"), [(1, 0), (2, 2), (3, 4)])
def test_each_round_falls_back(job: Job, number: int, before: int) -> None:
    """A round that fails as a whole gives its calls back and is read one by one."""
    job.add("ab")
    job.round_error[number] = BatchError("batch expired")
    job.run()
    assert len(job.rounds()) == number
    assert job.of("a") == _one_by_one("a")
    assert job.of("b") == _one_by_one("b")
    assert job.events[-1] == "source 0 read"
    assert job.calls() == before + 6
    assert job.learned() == "ab"
    assert job.failures() == {}


@pytest.mark.parametrize("number", [2, 3])
def test_a_failed_passage_stays_out_of_the_fallback(job: Job, number: int) -> None:
    job.add("ab")
    job.batch_error = lambda n, label, _part: (
        FLEX_DEADLINE_ERROR if (n, label) == (1, "a") else None
    )
    job.round_error[number] = BatchError("batch expired")
    job.run()
    assert job.of("a") == []
    assert job.of("b") == _one_by_one("b")
    assert list(job.failures()) == ["a"]
    assert job.calls() == number + 3
    assert job.sources() == ["partial"]


@pytest.mark.parametrize("number", [1, 2, 3])
def test_one_bad_passage_is_asked_again(job: Job, number: int) -> None:
    job.add("ab")
    job.batch_error = lambda n, label, _part: (
        UNREADABLE if (n, label) == (number, "a") else None
    )
    job.run()
    assert len(job.rounds()) == 3
    assert job.of("a") == [f"call {number}: a", "write a"]
    assert job.of("b") == ["write b"]
    assert job.calls() == 6 + 1
    assert job.learned() == "ab"
    assert job.failures() == {}
    assert job.sources() == ["read"]


@pytest.mark.parametrize("number", [1, 2, 3])
@pytest.mark.parametrize(("error", "tries"), [(UNREADABLE, 3), (FLEX_DEADLINE_ERROR, 0)])
def test_one_bad_passage_keeps_the_rest(
    job: Job, number: int, error: str, tries: int
) -> None:
    """A passage that never comes good fails alone; a slow one is not asked again."""
    job.add("ab")
    job.batch_error = lambda n, label, _part: (
        error if (n, label) == (number, "a") else None
    )
    job.call_error = "still unreadable"
    job.run()
    with_a = ["round 1: a b", "round 2: a b", "round 3: a/0 b/0"]
    without_a = ["round 1: b", "round 2: b", "round 3: b/0"]
    assert job.rounds() == with_a[:number] + without_a[number:]
    assert job.of("a") == [f"call {number}: a"] * tries
    assert job.of("b") == ["write b"]
    assert job.calls() == 2 * number + (3 - number) + tries
    assert job.learned() == "b"
    assert list(job.failures()) == ["a"]
    assert (job.failures()["a"] == "still unreadable") is bool(tries)
    assert job.sources() == ["partial"]


@pytest.mark.parametrize(("error", "tries"), [(UNREADABLE, 3), (FLEX_DEADLINE_ERROR, 0)])
def test_other_slices_of_a_failed_passage_are_left(
    job: Job, error: str, tries: int
) -> None:
    job.add("ab")
    job.audited["a"] = 60
    job.batch_error = lambda n, label, _part: error if (n, label) == (3, "a") else None
    job.call_error = "still unreadable"
    job.run()
    assert job.rounds()[2] == "round 3: a/0 a/1 a/2 b/0"
    assert job.of("a") == ["call 3: a"] * tries
    assert job.learned() == "b"
    assert list(job.failures()) == ["a"]


def test_a_write_that_fails_keeps_the_rest(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    job.add("abc")
    write = rel._write_result

    def broken(result: Any, *args: Any) -> None:
        if job.labels[result.chunk_id] == "b":
            raise RuntimeError("row refused")
        write(result, *args)

    monkeypatch.setattr(rel, "_write_result", broken)
    job.run()
    assert job.events[3:] == ["write a", "write c", "source 0 partial"]
    assert job.learned() == "ac"
    assert job.failures() == {"b": "row refused"}


def test_every_passage_failing_retries_the_job(job: Job) -> None:
    job.add("ab")
    job.batch_error = lambda *_a: FLEX_DEADLINE_ERROR
    with pytest.raises(rel.RelationsError, match="all 2 relations chunks failed"):
        job.run()
    assert job.calls() == 2
    assert job.sources() == ["extracting"]


# --- credit ---


@pytest.mark.parametrize("number", [1, 2, 3])
def test_billing_refusal_retries_the_job(job: Job, number: int) -> None:
    """A refusal in the middle of a batch ends the job; no passage is marked failed."""
    job.add("ab")
    job.add("c")
    job.batch_error = lambda n, label, _part: (
        NO_CREDIT if (n, label) == (number, "b") else None
    )
    with pytest.raises(rel.RelationsError, match="credit or key-limit"):
        job.run()
    assert len(job.rounds()) == number
    assert job.events[number:] == ["sibling 1 requeued"]
    assert job.learned() == ""
    assert job.failures() == {}
    assert job.jobs() == [("running", 1), ("queued", 0)]
    assert job.sources() == ["extracting", "extracting"]
    assert job.calls() == 3 * number


def test_refusal_is_noticed_on_a_passage_that_already_failed(job: Job) -> None:
    """Billing is checked first, before the slice of a failed passage is skipped."""
    job.add("a")
    job.audited["a"] = 60
    job.batch_error = lambda n, _label, part: (
        {0: FLEX_DEADLINE_ERROR, 1: NO_CREDIT}.get(part) if n == 3 else None
    )
    with pytest.raises(rel.RelationsError, match="credit or key-limit"):
        job.run()


@pytest.mark.parametrize("number", [1, 2, 3])
def test_backup_provider_takes_over_from_the_refused_round(
    job: Job, backup: None, number: int
) -> None:
    """Later rounds skip the batch, so only the one-by-one calls are counted."""
    job.add("ab")
    job.batch_error = lambda n, label, _part: (
        NO_CREDIT if (n, label) == (number, "a") else None
    )
    job.run()
    assert len(job.rounds()) == number
    later = list(range(number + 1, 4))
    assert job.of("a") == [f"call {n}: a" for n in [number, *later]] + ["write a"]
    assert job.of("b") == [f"call {n}: b" for n in later] + ["write b"]
    assert job.calls() == 2 * number + 1 + 2 * len(later)
    assert job.learned() == "ab"
    assert job.failures() == {}


@pytest.mark.parametrize("letters", ["ab", "abcdefghi"])
def test_known_empty_account_reads_one_by_one_and_leaves_siblings(
    job: Job, backup: None, monkeypatch: pytest.MonkeyPatch, letters: str
) -> None:
    job.add(letters)
    job.add("z")
    monkeypatch.setattr(rel, "credit_breaker_open", lambda _url: True)
    job.run()
    now = letters[: rel.FLEX_BUNDLE_MAX_WINDOWS]
    assert job.rounds() == []
    assert all(job.of(label) == _one_by_one(label) for label in now)
    assert job.learned() == now
    assert job.jobs()[1] == ("queued", 0)
    whole = now == letters
    assert (job.events[-1] == "source 0 read") is whole
    assert job.jobs()[0][0] == ("running" if whole else "done")


# --- the spending limit ---


@pytest.mark.parametrize(
    ("limit", "rounds", "learned"),
    [
        (1, ["round 1: a"], ""),
        (3, ["round 1: a b", "round 2: a"], ""),
        (5, ["round 1: a b", "round 2: a b", "round 3: a/0"], "a"),
    ],
)
def test_limit_inside_each_round(
    job: Job,
    monkeypatch: pytest.MonkeyPatch,
    limit: int,
    rounds: list[str],
    learned: str,
) -> None:
    _limit(monkeypatch, limit)
    job.add("ab")
    with pytest.raises(rel.FrontierCapReached):
        job.run()
    assert job.rounds() == rounds
    assert job.calls() == limit
    assert job.learned() == learned
    assert job.failures() == {}
    assert job.sources() == ["extracting"]


def test_limit_between_slices_keeps_counter_right(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slices already counted for a passage that does not fit are given back."""
    _limit(monkeypatch, 7)
    job.add("ab")
    job.audited["b"] = 60
    # a's slice is call 5; b's first two are 6 and 7; b's third does not fit.
    with pytest.raises(rel.FrontierCapReached):
        job.run()
    assert job.rounds()[2] == "round 3: a/0"
    assert job.calls() == 5
    assert job.learned() == "a"
    assert job.sources() == ["extracting"]


@pytest.mark.parametrize("number", [1, 2, 3])
def test_limit_on_the_single_retry_fails_nothing(
    job: Job, monkeypatch: pytest.MonkeyPatch, number: int
) -> None:
    """No room for the retry: the passage waits and is not marked failed."""
    _limit(monkeypatch, 2 * number)
    job.add("ab")
    job.batch_error = lambda n, label, _part: (
        UNREADABLE if (n, label) == (number, "a") else None
    )
    with pytest.raises(rel.FrontierCapReached):
        job.run()
    assert job.of("a") == []
    assert job.calls() == 2 * number
    assert job.failures() == {}
    assert job.learned() == ("b" if number == 3 else "")


# --- siblings ---


def test_blocked_email_sibling_is_closed_before_reopening(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rel, "_load_chunks", lambda _: ("pdf", [("first", "private", None)]))
    check = Mock(return_value=True)
    reopen = Mock(side_effect=AssertionError("blocked attachment reopened"))
    finish = Mock()
    monkeypatch.setattr(rel.email_files, "skip_unless_allowed", check)
    monkeypatch.setattr(rel, "reopen_failed_source", reopen)
    monkeypatch.setattr(rel, "_finish_sibling_job", finish)
    bundle = rel._Bundle([], {}, {}, {})
    unsettled = {"job": "job"}

    rel._add_siblings(Mock(), bundle, [("job", "attachment", "first")], unsettled, None)

    check.assert_called_once_with("attachment")
    finish.assert_called_once_with("job", requeue=False)
    assert not unsettled
    assert not bundle.windows and not bundle.siblings


def test_sibling_is_read_with_the_job(job: Job) -> None:
    job.add("a")
    job.add("bc")
    job.run()
    assert job.events == [
        "round 1: a b c",
        "round 2: a b c",
        "round 3: a/0 b/0 c/0",
        "write a",
        "write b",
        "write c",
        "source 1 read",
        "sibling 1 done",
        "source 0 read",
    ]
    assert job.jobs() == [("running", 1), ("done", 1)]
    assert job.calls() == 9
    assert job.learned() == "abc"


PEOPLE = ("- Ann Reed: buyer at a customer", "- Bo Lind: our designer", "")


@pytest.fixture()
def lists(job: Job, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """The people list of every first question, by passage; each source has its own."""
    seen: dict[str, list[str]] = {}
    before, after = rel.load_message_relations_prompt().split("{{people_context}}")
    before, after = before[-60:], after[:60]

    def note(prompt: str) -> None:
        if _round_of(prompt) == 1:
            seen.setdefault(_label_of(prompt), []).append(
                prompt.split(before, 1)[1].split(after, 1)[0]
            )

    flex, chat = job._flex, job._chat

    def noted_flex(model: str, items: list[BatchItem], **more: Any) -> dict[str, BatchResult]:
        for item in items:
            note(item.prompt)
        return flex(model, items, **more)

    def noted_chat(messages: list[dict[str, Any]], *more: Any) -> dict[str, Any]:
        note(messages[0]["content"])
        return chat(messages, *more)

    monkeypatch.setattr(rel, "run_flex", noted_flex)
    monkeypatch.setattr(rel, "_post_chat", noted_chat)
    monkeypatch.setattr(rel, "_people_context", lambda s: PEOPLE[job.source_ids.index(s)])
    return seen


@pytest.mark.parametrize("retried", [False, True], ids=["bundle", "asked again one by one"])
def test_each_window_is_asked_with_its_own_conversations_people(
    job: Job, lists: dict[str, list[str]], retried: bool
) -> None:
    """A borrowed conversation without a list gets none, not its neighbour's (#3273)."""
    for letters in ("ab", "cd", "e"):
        job.add(letters)
    job.batch_error = lambda n, _label, _part: UNREADABLE if retried and n == 1 else None
    job.run()
    assert job.rounds()[0] == "round 1: a b c d e"
    times = 2 if retried else 1
    assert lists == {
        **{label: [PEOPLE[0]] * times for label in "ab"},
        **{label: [PEOPLE[1]] * times for label in "cd"},
        "e": ["(not known)"] * times,
    }


@pytest.mark.parametrize("path", ["single calls", "failed bundle"])
def test_a_conversation_read_with_single_calls_has_its_own_people(
    job: Job,
    lists: dict[str, list[str]],
    backup: None,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    job.add("a")
    job.add("c")
    if path == "single calls":
        monkeypatch.setattr(rel, "credit_breaker_open", lambda _url: True)
    else:
        job.round_error[1] = BatchError("batch expired")
    job.run()
    assert {tuple(set(seen)) for label, seen in lists.items() if label == "a"} == {(PEOPLE[0],)}
    lists.clear()
    job.db.execute("UPDATE cmap.job SET state = 'running' WHERE id = %s", (job.job_ids[1],))
    job.db.commit()
    rel.handle_relations({"id": job.job_ids[1], "payload": {"source_id": job.source_ids[1]}})
    assert set(lists["c"]) == {PEOPLE[1]}


def test_a_borrowed_window_has_the_fingerprint_of_one_read_alone(
    job: Job, lists: dict[str, list[str]]
) -> None:
    job.add("a")
    job.add("c")

    def question() -> str:
        [[found]] = job._rows(
            "SELECT e.payload->>'question' FROM cmap.extraction e JOIN cmap.chunk c "
            "ON c.id = e.chunk_id WHERE c.source_id = %s AND e.stage = 'relations'",
            (job.source_ids[1],),
        )
        return found

    job.run()
    borrowed = question()
    job.db.execute("DELETE FROM cmap.extraction")
    job.db.execute("DELETE FROM cmap.mention")
    job.db.commit()
    rel.handle_relations({"payload": {"source_id": job.source_ids[1]}})
    assert job.rounds()[0] == "round 1: a c" and job.rounds()[3] == "round 1: c"
    assert borrowed and question() == borrowed


def test_sibling_with_a_failed_passage_is_still_settled(job: Job) -> None:
    job.add("a")
    job.add("bc")
    job.batch_error = lambda n, label, _part: (
        FLEX_DEADLINE_ERROR if (n, label) == (2, "b") else None
    )
    job.run()
    assert job.sources() == ["read", "partial"]
    assert job.jobs()[1] == ("done", 1)
    assert job.learned() == "ac"


@pytest.mark.parametrize("number", [1, 2, 3])
def test_fallback_puts_siblings_back(job: Job, number: int) -> None:
    job.add("a")
    job.add("b")
    job.round_error[number] = BatchError("batch expired")
    job.run()
    assert job.events[number] == "sibling 1 requeued"
    assert job.jobs() == [("running", 1), ("queued", 0)]
    assert job.sources() == ["read", "extracting"]
    assert job.learned() == "a"
    assert job.calls() == 2 * (number - 1) + 3


@pytest.mark.parametrize("when", ["claimed", "checked", "finished"])
def test_changed_sibling_is_closed(
    job: Job, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """A sibling reread meanwhile has a newer job of its own, so this one closes."""
    job.add("a")
    job.add("b")
    if when == "claimed":
        claim = rel._claim_sibling_message_jobs

        def claim_then_reread(limit: int) -> Any:
            claimed = claim(limit)
            job.reread(1)
            return claimed

        monkeypatch.setattr(rel, "_claim_sibling_message_jobs", claim_then_reread)
    else:
        name = "_still_current" if when == "checked" else "finish_source"
        real = getattr(rel, name)

        def reread_first(source_id: str, *args: Any, **kwargs: Any) -> Any:
            if source_id == job.source_ids[1]:
                job.reread(1)
            return real(source_id, *args, **kwargs)

        monkeypatch.setattr(rel, name, reread_first)
    job.run()
    assert "sibling 1 done" in job.events
    assert job.jobs()[1] == ("done", 1)
    assert job.sources() == ["read", "extracting"]
    assert job.rounds()[0] == ("round 1: a b" if when == "finished" else "round 1: a")
    assert job.learned() == "a"


def test_oversized_sibling_is_requeued(job: Job) -> None:
    """One that would overflow the bundle goes back; a later small one still fits."""
    job.add("a")
    job.add("bcdefghi")
    job.add("j")
    job.run()
    assert job.events[:2] == ["sibling 1 requeued", "round 1: a j"]
    assert job.jobs() == [("running", 1), ("queued", 0), ("done", 1)]
    assert job.sources() == ["read", "extracting", "read"]


def test_siblings_return_to_the_queue(job: Job) -> None:
    job.add("a")
    job.add("b")
    job.add("c")
    job.round_error[2] = RuntimeError("worker lost its connection")
    with pytest.raises(RuntimeError, match="lost its connection"):
        job.run()
    assert job.events[2:] == ["sibling 1 requeued", "sibling 2 requeued"]
    assert job.jobs() == [("running", 1), ("queued", 0), ("queued", 0)]
    assert job.calls() == 6, "calls already made are recorded"


def test_error_while_settling_returns_only_the_open_siblings(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    job.add("a")
    job.add("b")
    job.add("c")
    finish = rel.finish_source

    def broken(source_id: str, **kwargs: Any) -> str | None:
        if source_id == job.source_ids[2]:
            raise RuntimeError("database went away")
        return finish(source_id, **kwargs)

    monkeypatch.setattr(rel, "finish_source", broken)
    with pytest.raises(RuntimeError, match="went away"):
        job.run()
    assert job.events[-3:] == ["source 1 read", "sibling 1 done", "sibling 2 requeued"]
    assert job.jobs() == [("running", 1), ("done", 1), ("queued", 0)]


# --- long threads ---


def test_long_thread_queues_next_slice(job: Job) -> None:
    """Eight windows run now; the rest wait in a new job in the same place."""
    job.add("abcdefghi")
    job.add("z")
    job.run()
    assert job.rounds()[0] == "round 1: a b c d e f g h"
    assert job.learned() == "abcdefgh"
    assert job.jobs() == [("done", 1), ("queued", 0)], "a full bundle takes no sibling"
    assert job.sources() == ["extracting", "extracting"]
    following = job._rows(
        "SELECT n.id, n.state, n.created_at = o.created_at FROM cmap.job n, cmap.job o "
        "WHERE o.id = %s AND n.id <> o.id AND n.payload->>'source_id' = %s",
        (job.job_ids[0], job.source_ids[0]),
    )
    assert [row[1:] for row in following] == [("queued", True)]

    job.events.clear()
    job._rows(
        "UPDATE cmap.job SET state = 'running' WHERE id = %s RETURNING id",
        (following[0][0],),
    )
    rel.handle_relations(
        {"id": following[0][0], "payload": {"source_id": job.source_ids[0]}}
    )
    assert job.rounds()[0] == "round 1: i z"
    assert job.learned() == "abcdefghiz"
    assert job.sources() == ["read", "read"]


def test_long_thread_leaves_failed_passages_for_last(job: Job) -> None:
    job.add("abcdefghi")
    first = next(cid for cid, label in job.labels.items() if label == "a")
    rel.record_chunk_failure(first, "relations", "failed before")
    job.run()
    assert job.rounds()[0] == "round 1: b c d e f g h i"


def test_long_thread_whose_slice_fails_queues_nothing(job: Job) -> None:
    job.add("abcdefghi")
    job.batch_error = lambda *_a: FLEX_DEADLINE_ERROR
    with pytest.raises(rel.RelationsError, match="all 8 relations chunks failed"):
        job.run()
    assert job._rows("SELECT state FROM cmap.job") == [("running",)]
