"""Entity resolution (plan step 6).

The fixture test runs the real flat stage on the transcript fixture (recorded
ScaleDown), adds a second source standing in for the flowchart and the
procedure with the other spellings the step names, then resolves. Embeddings
are set per test so each cosine is known; the frontier judge and describer are
replayed fakes. No test calls a real model.
"""

from __future__ import annotations

import json
import math
import random
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import psycopg
import pytest
from conftest import fake_embeddings, fake_scaledown
from test_flat import TRANSCRIPT_FIXTURE, _seed_fixture, _seed_text

from brain.config import get_settings
from brain.corrections import entity_key, record_correction
from brain.db import get_pool
from brain.embed import vector_literal
from brain.extract.flat import handle_classify_extract
from brain.extract.normalize import normalize_name
from brain.graph.sql_read import _load_entities
from brain.intake import retract
from brain.intake.retract import handle_entity_orphans, retract_or_delete_source_data
from brain.read.pipeline import _store_chunks
from brain.resolve import resolve as resolve_mod
from brain.resolve import waiting
from brain.resolve.resolve import handle_resolve, run_resolve
from brain.visibility import _set_visibility


@pytest.fixture()
def frontier_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BRAIN_SCALEDOWN_ENABLED", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "test-scaledown-key")
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


ALIAS_PAIRS = (
    Path(__file__).resolve().parents[3]
    / "evals/bakeoffs/company-map-2026-11/2026-11-04-stage-2-alias-pairs.json"
)


@pytest.fixture(autouse=True)
def name_vectors(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[float]]:
    """Name-only embeddings (#399): a test may pin a name's vector here;
    otherwise a name reuses the stored embedding of the mention or entity it
    names, so older tests keep the cosines they set, and else gets its own
    direction. No test calls the real embeddings API through ``embed_names``."""
    pinned: dict[str, list[float]] = {}

    def fake(
        names: list[str], settings: Any, usage: dict[str, int]
    ) -> list[list[float]]:
        del settings, usage
        out = []
        with psycopg.connect(get_settings().database_url) as conn:
            for name in names:
                if name in pinned:
                    out.append(pinned[name])
                    continue
                row = conn.execute(
                    "SELECT embedding::text FROM cmap.mention WHERE surface_name = %s "
                    "AND embedding IS NOT NULL UNION ALL "
                    "SELECT embedding::text FROM cmap.entity WHERE canonical_name = %s "
                    "AND embedding IS NOT NULL LIMIT 1",
                    (name, name),
                ).fetchone()
                out.append(
                    [float(v) for v in row[0].strip("[]").split(",")]
                    if row
                    else _unit(f"name:{name}")
                )
        return out

    monkeypatch.setattr(resolve_mod, "embed_names", fake)
    return pinned


def _dims() -> int:
    return get_settings().brain_embed_dims


def _unit(seed: str) -> list[float]:
    rng = random.Random(seed)
    vector = [rng.gauss(0.0, 1.0) for _ in range(_dims())]
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector]


def _at_cosine(base: list[float], cosine: float, seed: str) -> list[float]:
    """A unit vector with exactly ``cosine`` to unit vector ``base``."""
    other = _unit(seed)
    dot = sum(a * b for a, b in zip(base, other, strict=True))
    ortho = [o - dot * b for o, b in zip(other, base, strict=True)]
    norm = math.sqrt(sum(value * value for value in ortho))
    sine = math.sqrt(1.0 - cosine * cosine)
    return [cosine * b + sine * o / norm for b, o in zip(base, ortho, strict=True)]


def _mention(
    db: Any,
    source_id: str,
    entity_type: str,
    surface: str,
    vector: list[float] | None,
    quote: str | None = None,
) -> str:
    chunk_id = db.execute(
        "SELECT id FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal LIMIT 1",
        (source_id,),
    ).fetchone()[0]
    row = db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
        "quote, embedding) VALUES (%s, %s, %s, %s, %s, %s::vector) RETURNING id",
        (
            chunk_id,
            entity_type,
            surface,
            normalize_name(surface, entity_type),
            quote or f"{surface} was mentioned.",
            vector_literal(vector) if vector is not None else None,
        ),
    ).fetchone()
    db.commit()
    return str(row[0])


def _entity_of(db: Any, mention_id: str) -> str:
    return str(
        db.execute(
            "SELECT entity_id FROM cmap.mention WHERE id = %s", (mention_id,)
        ).fetchone()[0]
    )


class FakeFrontier:
    """Judge answers from ``same`` (mention name → candidate name substring);
    describer answers from ``names`` (entity type → canonical name)."""

    def __init__(
        self, same: dict[str, str] | None = None, names: dict[str, str] | None = None
    ) -> None:
        self.same = same or {}
        self.names = names or {}
        self.judge_prompts: list[dict[str, Any]] = []
        self.describe_prompts: list[str] = []

    @staticmethod
    def _block(prompt: str, label: str) -> Any:
        return json.loads(prompt.split(f"{label}:\n<<<\n", 1)[1].split("\n>>>", 1)[0])

    def __call__(
        self, messages: list[dict[str, Any]], settings: Any, max_tokens: int = 4000
    ) -> dict[str, Any]:
        del settings
        prompt = str(messages[-1]["content"])
        if "CANDIDATES:" in prompt:
            mention = self._block(prompt, "MENTION")
            candidates = self._block(prompt, "CANDIDATES")
            self.judge_prompts.append({"mention": mention, "candidates": candidates})
            target = self.same.get(mention["name"])
            pick = None
            for candidate in candidates:
                if (
                    target
                    and target.casefold() in candidate["canonical_name"].casefold()
                ):
                    pick = candidate["id"]
            answer = {"same_as": pick, "confidence": 0.9, "reason": "test"}
        else:
            self.describe_prompts.append(prompt)
            entity_type = prompt.split("TYPE: ", 1)[1].split("\n", 1)[0]
            answer = {
                "canonical_name": self.names.get(entity_type, ""),
                "description": "Described.",
            }
        return {
            "choices": [{"message": {"content": json.dumps(answer)}}],
            "usage": {"total_tokens": 50},
        }


def _fake(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> FakeFrontier:
    fake = FakeFrontier(**kwargs)
    monkeypatch.setattr(resolve_mod, "_post_chat", fake)
    return fake


def test_fixtures_join_jessica_and_the_approval_process(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """Done-when: one Person Jessica across ≥2 sources; one licensing-approval Process."""
    fake_embeddings(monkeypatch)
    fake_scaledown(monkeypatch, "transcript.json")
    transcript = _seed_fixture(db, TRANSCRIPT_FIXTURE, "transcript")
    handle_classify_extract({"payload": {"source_id": transcript}})
    # Give every flat mention its own direction, then place the named spellings.
    for (mention_id,) in db.execute("SELECT id FROM cmap.mention").fetchall():
        db.execute(
            "UPDATE cmap.mention SET embedding = %s::vector WHERE id = %s",
            (vector_literal(_unit(str(mention_id))), mention_id),
        )
    db.commit()
    approval = _unit("licensing approval")
    db.execute(
        "UPDATE cmap.mention SET embedding = %s::vector "
        "WHERE entity_type = 'Process' AND normalized_name = 'licensor signoff'",
        (vector_literal(approval),),
    )
    db.commit()

    flowchart = _seed_text(
        db,
        'FLOWCHART. n4 "Record sign-off (Jessica)". Licensing approval is recorded by J. '
        "Jessica Smith owns the licensing manager's sign-off.",
        "flowchart",
    )
    _mention(db, flowchart, "Person", "Jessica Smith", _unit("jessica smith"))
    _mention(db, flowchart, "Person", "J.", _unit("j initial"))
    _mention(
        db, flowchart, "Role", "the licensing manager's sign-off", _unit("role signoff")
    )
    process = _mention(
        db,
        flowchart,
        "Process",
        "licensing approval",
        _at_cosine(approval, 0.86, "near"),
    )
    fake = _fake(
        monkeypatch,
        same={
            "licensing approval": "licensor sign-off",
            "the licensor sign-off": "licensing approval",
        },
        names={"Person": "Jessica Smith (Licensing Manager)"},
    )

    stats = run_resolve()

    people = db.execute(
        "SELECT canonical_name, source_count FROM cmap.entity "
        "WHERE entity_type = 'Person' AND canonical_name ILIKE 'jessica%%'"
    ).fetchall()
    assert people == [("Jessica Smith (Licensing Manager)", 2)]
    jessica = db.execute(
        "SELECT DISTINCT entity_id FROM cmap.mention WHERE entity_type = 'Person' "
        "AND normalized_name IN ('jessica', 'j', 'jessica smith')"
    ).fetchall()
    assert len(jessica) == 1
    role = db.execute(
        "SELECT entity_type FROM cmap.mention WHERE surface_name = 'the licensing manager''s sign-off'"
    ).fetchone()
    assert role[0] == "Role"
    sign_off = db.execute(
        "SELECT entity_id FROM cmap.mention WHERE entity_type = 'Process' "
        "AND normalized_name = 'licensor signoff'"
    ).fetchone()[0]
    assert str(sign_off) == _entity_of(db, process)
    assert stats.get("judge_calls", 0) >= 1
    assert all("Jessica" not in item["mention"]["name"] for item in fake.judge_prompts)
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.mention WHERE entity_id IS NULL"
        ).fetchone()[0]
        == 0
    )


def test_first_name_unique_match(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    fake = _fake(monkeypatch)
    source = _seed_text(db, "Jessica Smith approves. Jessica files it.", "first-unique")
    full = _mention(db, source, "Person", "Jessica Smith", _unit("a"))
    short = _mention(db, source, "Person", "Jessica", _unit("b"))
    run_resolve()
    assert _entity_of(db, full) == _entity_of(db, short)
    assert fake.judge_prompts == []


def test_first_name_ambiguous_goes_to_judge(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    fake = _fake(monkeypatch, same={"Jessica": "Wong"})
    source = _seed_text(
        db, "Jessica Smith and Jessica Wong. Jessica replied.", "first-ambiguous"
    )
    _mention(db, source, "Person", "Jessica Smith", _unit("smith"))
    wong = _mention(db, source, "Person", "Jessica Wong", _unit("wong"))
    short = _mention(db, source, "Person", "Jessica", _unit("short"))
    run_resolve()
    assert len(fake.judge_prompts) == 1
    names = sorted(
        item["canonical_name"] for item in fake.judge_prompts[0]["candidates"]
    )
    assert names == ["Jessica Smith", "Jessica Wong"]
    assert _entity_of(db, short) == _entity_of(db, wong)


def test_a_removal_mark_is_never_a_name(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """#520: not linked, not learned as a spelling, no entry of its own."""
    fake = _fake(monkeypatch)
    source = _seed_text(db, "Jessica Smith uses [password removed].", "marks")
    person = _mention(db, source, "Person", "Jessica Smith", _unit("smith"))
    run_resolve()
    # The state found live: the mark is already a spelling of that person.
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang, source) "
        "VALUES (%s, 'Person', '[password removed]', 'en', 'resolve')",
        (_entity_of(db, person),),
    )
    overwritten = _mention(db, source, "Person", "Jessica", _unit("a"))
    waiting_one = _mention(db, source, "Person", "Jess", _unit("b"))
    db.execute(
        "UPDATE cmap.mention SET normalized_name = '[password removed]' WHERE id = ANY(%s::uuid[])",
        ([overwritten, waiting_one],),
    )
    db.execute("UPDATE cmap.mention SET waits_since = now() WHERE id = %s", (waiting_one,))
    fresh = [
        _mention(db, source, kind, mark, _unit(mark))
        for kind in ("Person", "Customer")
        for mark in (
            "[password removed]", "[credential removed]", "[message removed]",
            "[password removed]@popcre.com", "Login [credential removed] form",
        )
    ]
    control = _mention(db, source, "Customer", "Password Reset Ltd", _unit("control"))
    before = db.execute("SELECT count(*) FROM cmap.entity").fetchone()[0]
    db.commit()
    run_resolve()
    db.rollback()
    linked = db.execute(
        "SELECT id::text FROM cmap.mention WHERE entity_id IS NOT NULL AND id = ANY(%s::uuid[])",
        ([overwritten, waiting_one, *fresh, control],),
    ).fetchall()
    assert linked == [(control,)]
    assert db.execute("SELECT count(*) FROM cmap.entity").fetchone()[0] == before + 1
    assert db.execute(
        "SELECT count(*) FROM cmap.entity_alias WHERE strpos(normalized_name, 'removed') > 0"
    ).fetchone()[0] == 1
    assert fake.judge_prompts == []
    assert not waiting.names_are_due(db)


def test_first_name_waits_for_fuller_names_in_the_same_batch(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """#1152: one known Jessica is not proof while another is still unlinked."""
    fake = _fake(monkeypatch, same={"Jessica": "Wong"})
    first = _seed_text(db, "Jessica Smith approves.", "batch-known")
    _mention(db, first, "Person", "Jessica Smith", _unit("smith"))
    run_resolve()
    source = _seed_text(db, "Jessica Wong left. Jessica replied.", "batch-short")
    wong = _mention(db, source, "Person", "Jessica Wong", _unit("wong"))
    short = _mention(db, source, "Person", "Jessica", _unit("short"))
    run_resolve()
    assert [item["mention"]["name"] for item in fake.judge_prompts] == ["Jessica"]
    assert _entity_of(db, short) == _entity_of(db, wong)


def test_one_failed_judge_call_keeps_the_answers_beside_it(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, name_vectors: Any
) -> None:
    """#1152: a retry must not pay again for judgments that succeeded."""
    fake = _fake(monkeypatch, same={"tracker": "Artwork Log", "ledger": "Order Book"})
    source = _seed_text(db, "Artwork log, tracker, order book, ledger.", "siblings")
    for i in range(50):  # enough known systems for two judgments in one wave
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name, embedding) "
            "VALUES ('System', %s, %s::vector)",
            (f"Filler {i}", vector_literal(_unit(f"filler {i}"))),
        )
    ids = {}
    for known, spelling in (("Artwork Log", "tracker"), ("Order Book", "ledger")):
        base = _unit(known)
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name, embedding) "
            "VALUES ('System', %s, %s::vector)",
            (known, vector_literal(base)),
        )
        ids[spelling] = _mention(
            db, source, "System", spelling, _at_cosine(base, 0.85, spelling)
        )

    def one_fails(messages: Any, *args: Any, **kwargs: Any) -> Any:
        prompt = str(messages[-1]["content"])
        if fake._block(prompt, "MENTION")["name"] == "tracker":
            raise resolve_mod.ResolveError("provider returned HTTP 500")
        return fake(messages, *args, **kwargs)

    monkeypatch.setattr(resolve_mod, "_post_chat", one_fails)
    with pytest.raises(resolve_mod.ResolveError, match="HTTP 500"):
        run_resolve()
    db.commit()
    assert _entity_of(db, ids["ledger"]) != "None"
    assert _entity_of(db, ids["tracker"]) == "None"


def test_embedding_threshold(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """≥0.92 assigns without the judge; [0.80, 0.92) asks it; below 0.80 is new."""
    fake = _fake(monkeypatch)
    source = _seed_text(
        db, "Artwork Log, the art log, the artwork tracker, the PO system.", "embed"
    )
    base = _unit("artwork log")
    log = _mention(db, source, "System", "Artwork Log Sheet", base)
    close = _mention(db, source, "System", "art log", _at_cosine(base, 0.95, "close"))
    band = _mention(db, source, "System", "tracker", _at_cosine(base, 0.85, "band"))
    far = _mention(db, source, "System", "PO", _at_cosine(base, 0.30, "far"))
    run_resolve()
    assert _entity_of(db, close) == _entity_of(db, log)
    assert [item["mention"]["name"] for item in fake.judge_prompts] == ["tracker"]
    assert _entity_of(db, band) != _entity_of(db, log)
    assert _entity_of(db, far) != _entity_of(db, log)
    names = {
        row[0]
        for row in db.execute("SELECT canonical_name FROM cmap.entity").fetchall()
    }
    assert "Artwork Log Sheet" in names and "Tracker" in names


def test_judge_no_means_new_entity(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    fake = _fake(monkeypatch)
    source = _seed_text(db, "Sample room review and sample room booking.", "judge-no")
    base = _unit("sample room")
    review = _mention(db, source, "Process", "sample room review", base)
    booking = _mention(
        db, source, "Process", "room booking", _at_cosine(base, 0.88, "booking")
    )
    run_resolve()
    assert len(fake.judge_prompts) == 1
    assert _entity_of(db, review) != _entity_of(db, booking)
    decided = db.execute(
        "SELECT decided_same FROM cmap.resolve_decision WHERE mention_id = %s",
        (booking,),
    ).fetchall()
    assert decided == [(False,)]


def test_second_pass_does_not_reask(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    fake = _fake(monkeypatch)
    source = _seed_text(db, "Sample room review and sample room booking.", "reask")
    base = _unit("sample room 2")
    _mention(db, source, "Process", "sample room review", base)
    booking = _mention(
        db, source, "Process", "room booking", _at_cosine(base, 0.88, "booking2")
    )
    run_resolve()
    created = _entity_of(db, booking)
    db.execute("UPDATE cmap.mention SET entity_id = NULL WHERE id = %s", (booking,))
    db.execute("DELETE FROM cmap.entity WHERE id = %s", (created,))
    db.commit()
    handle_resolve({"payload": {}})
    assert len(fake.judge_prompts) == 1
    assert _entity_of(db, booking) != "None"


def test_describe_runs_once_per_count(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    fake = _fake(monkeypatch, names={"System": "Artwork Log"})
    fake_embeddings(monkeypatch)
    source = _seed_text(db, "artwork log three times", "describe")
    for index in range(3):
        _mention(
            db, source, "System", "artwork log", _unit("x"), quote=f"quote {index}"
        )
    run_resolve()
    run_resolve()
    assert len(fake.describe_prompts) == 1
    row = db.execute(
        "SELECT canonical_name, mention_count, source_count, embedding FROM cmap.entity"
    ).fetchone()
    assert row[:3] == ("Artwork Log", 3, 1)
    # #1921: which sources the description was written from.
    assert db.execute("SELECT description_sources::text[] FROM cmap.entity").fetchone()[
        0
    ] == [str(source)]
    refreshed = 0.001 * len("Artwork Log — Described.")
    assert float(str(row[3]).strip("[]").split(",")[0]) == pytest.approx(refreshed)


def test_cap_hit_then_rerun_describes_remaining(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """A describe pass cut off by the frontier cap resumes on the next run."""
    fake = _fake(monkeypatch, names={"System": "Artwork Log", "Process": "Sample Room"})
    fake_embeddings(monkeypatch)
    source = _seed_text(db, "artwork log and sample room", "cap-resume")
    for index in range(3):
        _mention(db, source, "System", "artwork log", _unit("x"), quote=f"a {index}")
        _mention(db, source, "Process", "sample room", _unit("y"), quote=f"b {index}")
    monkeypatch.setenv("BRAIN_MAX_FRONTIER_CALLS_PER_JOB", "1")
    get_settings.cache_clear()
    db.execute("DELETE FROM cmap.job")
    db.commit()
    # Once the names are linked, continue description and assign functions.
    handle_resolve({"payload": {}})
    queued = db.execute("SELECT kind FROM cmap.job WHERE state = 'queued'").fetchall()
    kinds = {row[0] for row in queued}
    assert {"resolve", "function_assign"} <= kinds
    assert "project" not in kinds
    described = db.execute(
        "SELECT count(*) FROM cmap.entity WHERE described_at_count = mention_count"
    ).fetchone()[0]
    assert described == 1
    monkeypatch.setenv("BRAIN_MAX_FRONTIER_CALLS_PER_JOB", "10")
    get_settings.cache_clear()
    stats = run_resolve()
    assert stats["described"] == 1
    assert len(fake.describe_prompts) == 2
    rows = db.execute(
        "SELECT canonical_name, described_at_count FROM cmap.entity ORDER BY canonical_name"
    ).fetchall()
    assert rows == [("Artwork Log", 3), ("Sample Room", 3)]


def test_a_description_an_incomplete_report_waits_on_is_written_first(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """#1921: otherwise names are taken by id, and reports wait for many runs."""
    _fake(monkeypatch, names={"System": "Artwork Log", "Process": "Sample Room"})
    fake_embeddings(monkeypatch)
    source = _seed_text(db, "artwork log and sample room", "awaited")
    for index in range(3):
        _mention(db, source, "System", "artwork log", _unit("x"), quote=f"a {index}")
        _mention(db, source, "Process", "sample room", _unit("y"), quote=f"b {index}")
    monkeypatch.setenv("BRAIN_MAX_FRONTIER_CALLS_PER_JOB", "10")
    get_settings.cache_clear()
    run_resolve()
    first, last = [
        row[0] for row in db.execute("SELECT id FROM cmap.entity ORDER BY id").fetchall()
    ]
    db.execute("UPDATE cmap.entity SET description = NULL, described_at_count = 0")
    # A build is writing version 3: the report that waits is still in version 2.
    # Version 1 is older than both and no longer counts.
    for version, entity_id, waits in ((1, first, True), (2, last, True), (3, last, False)):
        db.execute(
            "INSERT INTO cmap.community (level, entity_ids, graph_version, incomplete) "
            "VALUES (0, %s, %s, %s)",
            ([entity_id], version, waits),
        )
    db.commit()
    monkeypatch.setenv("BRAIN_MAX_FRONTIER_CALLS_PER_JOB", "1")
    get_settings.cache_clear()

    run_resolve()

    described = db.execute(
        "SELECT id FROM cmap.entity WHERE described_at_count > 0"
    ).fetchall()
    assert [row[0] for row in described] == [last]


@pytest.mark.parametrize("answer", ["not json", '{"canonical_name": "", "description": ""}'])
def test_a_run_that_describes_nothing_does_not_queue_itself(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, answer: str
) -> None:
    """#2248: it would spend its paid calls again on every run, without end."""
    _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    source = _seed_text(db, "artwork log and sample room", "no-progress")
    for index in range(3):
        _mention(db, source, "System", "artwork log", _unit("x"), quote=f"a {index}")
        _mention(db, source, "Process", "sample room", _unit("y"), quote=f"b {index}")
    monkeypatch.setenv("BRAIN_MAX_FRONTIER_CALLS_PER_JOB", "10")
    get_settings.cache_clear()
    run_resolve()
    # Both wait again, as after a withdrawal, and one call is not enough for both.
    db.execute("UPDATE cmap.entity SET description = NULL, described_at_count = 0")
    db.execute("DELETE FROM cmap.job")
    db.commit()
    monkeypatch.setenv("BRAIN_MAX_FRONTIER_CALLS_PER_JOB", "1")
    get_settings.cache_clear()
    calls: list[int] = []

    def _post_chat(messages: Any, settings: Any, max_tokens: int = 4000) -> Any:
        del messages, settings, max_tokens
        calls.append(1)
        return {"choices": [{"message": {"content": answer}}], "usage": {}}

    monkeypatch.setattr(resolve_mod, "_post_chat", _post_chat)
    handle_resolve({"payload": {}})
    assert calls == [1]
    queued = db.execute("SELECT kind FROM cmap.job WHERE state = 'queued'").fetchall()
    kinds = {row[0] for row in queued}
    assert "resolve" not in kinds
    assert "function_assign" in kinds
    assert "project" not in kinds


def test_frontier_tolerates_trailing_comma_and_fence(
    monkeypatch: pytest.MonkeyPatch, frontier_env
) -> None:
    """Live smoke finding: describe answers may fence the JSON and add commas."""

    def _post_chat(
        messages: list, settings: Any, max_tokens: int = 4000
    ) -> dict[str, Any]:
        del messages, settings
        return {
            "choices": [
                {
                    "message": {
                        "content": '```json\n{\n  "canonical_name": "Thursday",\n'
                        '  "description": "A day.",\n}\n```'
                    }
                }
            ],
            "usage": {"total_tokens": 5},
        }

    monkeypatch.setattr(resolve_mod, "_post_chat", _post_chat)
    frontier = resolve_mod._Frontier(get_settings())
    assert frontier.ask("prompt") == {
        "canonical_name": "Thursday",
        "description": "A day.",
    }


def test_frontier_salvages_truncated_describe_fields(
    monkeypatch: pytest.MonkeyPatch, frontier_env
) -> None:
    """Live smoke finding: describe answers can be cut off at max_tokens."""

    def _post_chat(
        messages: list, settings: Any, max_tokens: int = 4000
    ) -> dict[str, Any]:
        del messages, settings
        return {
            "choices": [
                {
                    "message": {
                        "content": '```json\n{\n  "canonical_name": "Ilona",\n'
                        '  "description": "Ilona discusses the approval'
                    }
                }
            ],
            "usage": {"total_tokens": 5},
        }

    monkeypatch.setattr(resolve_mod, "_post_chat", _post_chat)
    frontier = resolve_mod._Frontier(get_settings())
    assert frontier.ask("prompt") == {"canonical_name": "Ilona"}


def test_frontier_accepts_content_block_lists(
    monkeypatch: pytest.MonkeyPatch, frontier_env
) -> None:
    """Step-8 smoke finding: some providers answer with content blocks."""

    def _post_chat(
        messages: list, settings: Any, max_tokens: int = 4000
    ) -> dict[str, Any]:
        del messages, settings
        return {
            "choices": [
                {
                    "message": {
                        "content": [
                            {"type": "text", "text": '{"canonical_name": "Ilona",'},
                            {"type": "text", "text": ' "description": "A day."}'},
                        ]
                    }
                }
            ],
            "usage": {"total_tokens": 5},
        }

    monkeypatch.setattr(resolve_mod, "_post_chat", _post_chat)
    frontier = resolve_mod._Frontier(get_settings())
    assert frontier.ask("prompt") == {
        "canonical_name": "Ilona",
        "description": "A day.",
    }


def test_frontier_retries_transient_failures(
    monkeypatch: pytest.MonkeyPatch, frontier_env
) -> None:
    """Step-8 smoke finding: one empty provider answer must not fail the job."""
    calls = {"count": 0}

    def _post_chat(
        messages: list, settings: Any, max_tokens: int = 4000
    ) -> dict[str, Any]:
        del messages, settings
        calls["count"] += 1
        if calls["count"] == 1:
            return {"choices": [{"message": {"content": None}}], "usage": {}}
        return {
            "choices": [{"message": {"content": '{"canonical_name": "Ilona"}'}}],
            "usage": {"total_tokens": 5},
        }

    monkeypatch.setattr(resolve_mod, "_post_chat", _post_chat)
    frontier = resolve_mod._Frontier(get_settings())
    assert frontier.ask("prompt") == {"canonical_name": "Ilona"}
    assert frontier.usage["frontier_calls"] == 2


def test_frontier_salvages_truncated_report_fields(
    monkeypatch: pytest.MonkeyPatch, frontier_env
) -> None:
    """Step-8 smoke finding: community reports can also be cut off."""

    def _post_chat(
        messages: list, settings: Any, max_tokens: int = 4000
    ) -> dict[str, Any]:
        del messages, settings
        content = (
            '```json\n{\n  "title": "Licensing Approval Workflow",\n'
            '  "summary": "This area covers the licensing approval process",\n'
            '  "findings": [\n'
            '    {"text": "The sign-off stalls.", "kind": "bottleneck", '
            '"stance": "report", "entity_ids": [], "source_ids": ["s1"]},\n'
            '    {"text": "cut off'
        )
        return {
            "choices": [{"message": {"content": content}}],
            "usage": {"total_tokens": 5},
        }

    monkeypatch.setattr(resolve_mod, "_post_chat", _post_chat)
    frontier = resolve_mod._Frontier(get_settings())
    assert frontier.ask("prompt") == {
        "title": "Licensing Approval Workflow",
        "summary": "This area covers the licensing approval process",
        "findings": [
            {
                "text": "The sign-off stalls.",
                "kind": "bottleneck",
                "stance": "report",
                "entity_ids": [],
                "source_ids": ["s1"],
            }
        ],
    }


def test_reports_stage_gets_a_larger_output_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#347: community reports run past 4,000 tokens; they get their own cap."""
    from brain.resolve import resolve as resolve_mod

    seen: list[int] = []

    def fake(messages: list, settings: Any, max_tokens: int = 4000) -> dict[str, Any]:
        del messages, settings
        seen.append(max_tokens)
        return {"choices": [{"message": {"content": "{}"}}], "usage": {}}

    monkeypatch.setattr(resolve_mod, "_post_chat", fake)

    resolve_mod._Frontier(get_settings(), "reports").ask("x")
    resolve_mod._Frontier(get_settings(), "resolve").ask("x")
    assert seen == [12000, 4000]


def test_spelling_rules() -> None:
    """#353: spacing variants, abbreviations and short forms are related names."""
    assert resolve_mod.compact_name("Click Up") == resolve_mod.compact_name("ClickUp")
    assert resolve_mod.names_overlap("lic manager", "licensing manager")
    assert resolve_mod.names_overlap("liz", "liz parkin")
    assert not resolve_mod.names_overlap("lic manager", "lic coordinator")
    assert not resolve_mod.names_overlap("creative designer", "technical designer")
    assert resolve_mod.is_abbreviation("dflow", "designflow")
    assert not resolve_mod.names_related("walmart", "homegood")
    assert not resolve_mod.names_related("disney", "nbc universal")


def test_compact_alias_joins_spacing_variants(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    fake = _fake(monkeypatch)
    source = _seed_text(db, "ClickUp and Click Up.", "compact")
    one = _mention(db, source, "System", "ClickUp", _unit("clickup"))
    two = _mention(db, source, "System", "Click Up", _unit("click up"))
    run_resolve()
    assert _entity_of(db, one) == _entity_of(db, two)
    assert fake.judge_prompts == []


def test_low_cosine_related_spelling_reaches_judge(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    fake = _fake(monkeypatch, same={"DFlow": "DesignFlow"})
    source = _seed_text(db, "DesignFlow, also called DFlow.", "abbrev")
    base = _unit("designflow")
    full = _mention(db, source, "System", "DesignFlow", base)
    short = _mention(db, source, "System", "DFlow", _at_cosine(base, 0.55, "dflow"))
    run_resolve()
    assert [item["mention"]["name"] for item in fake.judge_prompts] == ["DFlow"]
    assert _entity_of(db, full) == _entity_of(db, short)


def test_high_cosine_customer_goes_to_judge(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """Walmart / HomeGoods at cosine 0.95 is not merged without the judge."""
    fake = _fake(monkeypatch)
    source = _seed_text(db, "Walmart and HomeGoods buyers.", "customers")
    base = _unit("walmart")
    walmart = _mention(db, source, "Customer", "Walmart", base)
    homegoods = _mention(
        db, source, "Customer", "HomeGoods", _at_cosine(base, 0.95, "homegoods")
    )
    run_resolve()
    assert [item["mention"]["name"] for item in fake.judge_prompts] == ["Walmart"]
    assert _entity_of(db, walmart) != _entity_of(db, homegoods)


def _labelled_pairs() -> list[dict[str, Any]]:
    return json.loads(ALIAS_PAIRS.read_text(encoding="utf-8"))["pairs"]


def test_thresholds_fit_the_labelled_alias_pairs() -> None:
    """#399: on the 145 labelled pairs from #364, name-only cosine at 0.92 makes
    no wrong merge and the 0.60 judge floor keeps ≥90% of real aliases, while
    the stored ``name — quote`` text would wrongly merge at the same cut-off."""
    pairs = _labelled_pairs()
    assert len(pairs) == 145
    same = [p for p in pairs if p["same"]]
    different = [p for p in pairs if not p["same"]]
    assert not [p for p in different if p["cos_name"] >= resolve_mod.ASSIGN_COSINE]
    kept = sum(p["cos_name"] >= resolve_mod.JUDGE_COSINE for p in same) / len(same)
    assert kept >= 0.90
    assert [p for p in different if p["cos_quote"] >= resolve_mod.ASSIGN_COSINE]


def _pair(a: str, b: str) -> dict[str, Any]:
    return next(p for p in _labelled_pairs() if (p["a"], p["b"]) == (a, b))


def test_same_sentence_different_things_stay_separate(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    frontier_env,
    name_vectors: dict[str, list[float]],
) -> None:
    """#399: two roles named in one sentence (stored cosine 0.99) stay apart.

    Cosines are the labelled #364 values for Concept / Contract Reviewers."""
    pair = _pair("Concept Reviewers", "Contract Reviewers")
    assert pair["same"] == 0
    fake = _fake(monkeypatch)
    source = _seed_text(
        db, "Concept Reviewers and Contract Reviewers sign off.", "same-sentence"
    )
    stored = _unit("reviewers sentence")
    first = _mention(db, source, "Role", pair["a"], stored)
    second = _mention(
        db, source, "Role", pair["b"], _at_cosine(stored, pair["cos_quote"], "rv")
    )
    base = _unit("concept reviewers name")
    name_vectors[pair["a"]] = base
    name_vectors[pair["b"]] = _at_cosine(base, pair["cos_name"], "rv-name")
    run_resolve()
    assert _entity_of(db, first) != _entity_of(db, second)
    assert len(fake.judge_prompts) == 1


def test_rule_4_scores_names_not_quotes(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    frontier_env,
    name_vectors: dict[str, list[float]],
) -> None:
    """#399: a high stored cosine no longer auto-merges overlapping names; a
    high name cosine does, whatever the stored cosine."""
    fake = _fake(monkeypatch)
    source = _seed_text(
        db, "The PIM server and the PIM database. Later: art log.", "rule4-names"
    )
    stored = _unit("pim sentence")
    server = _mention(db, source, "System", "PIM server", stored)
    database = _mention(
        db, source, "System", "PIM database", _at_cosine(stored, 0.98, "pimdb")
    )
    log = _mention(db, source, "System", "Artwork Log", _unit("log stored"))
    art = _mention(
        db, source, "System", "art log", _at_cosine(_unit("log stored"), 0.40, "a")
    )
    pim = _unit("pim name")
    name_vectors["PIM server"] = pim
    name_vectors["PIM Server"] = pim
    name_vectors["PIM database"] = _at_cosine(pim, 0.70, "pimdb-name")
    name_vectors["PIM Database"] = name_vectors["PIM database"]
    logn = _unit("log name")
    name_vectors["Artwork Log"] = logn
    name_vectors["art log"] = _at_cosine(logn, 0.95, "art-name")
    name_vectors["Art Log"] = name_vectors["art log"]
    run_resolve()
    assert _entity_of(db, server) != _entity_of(db, database)
    assert len(fake.judge_prompts) == 1
    assert fake.judge_prompts[0]["mention"]["name"].startswith("PIM")
    assert _entity_of(db, log) == _entity_of(db, art)


# ------------------------------------------- G2 admin entity actions (gate)


def _admin_entity(
    db: Any, entity_type: str, name: str, vector: list[float] | None = None
) -> str:
    """One entity row as the admin actions see it."""
    row = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, embedding) "
        "VALUES (%s, %s, %s::vector) RETURNING id",
        (entity_type, name, vector_literal(vector) if vector is not None else None),
    ).fetchone()
    db.commit()
    return str(row[0])


def _assigned(
    db: Any,
    source_id: str,
    entity_type: str,
    surface: str,
    entity_id: str,
    vector: list[float] | None = None,
) -> str:
    """One mention already assigned to its entity (what a finished resolve left)."""
    mention_id = _mention(db, source_id, entity_type, surface, vector)
    db.execute(
        "UPDATE cmap.mention SET entity_id = %s WHERE id = %s",
        (entity_id, mention_id),
    )
    db.commit()
    return mention_id


def _alias(db: Any, entity_id: str, entity_type: str, norm: str) -> None:
    db.execute(
        "INSERT INTO cmap.entity_alias "
        "(entity_id, entity_type, normalized_name, lang, source) "
        "VALUES (%s, %s, %s, 'en', 'resolve') "
        "ON CONFLICT (entity_type, normalized_name) DO NOTHING",
        (entity_id, entity_type, norm),
    )
    db.commit()


def test_admin_merge_survives_rerun(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    client: Any,
    admin_headers: dict[str, str],
    frontier_env,
) -> None:
    """G2 gate: an admin merge survives a resolution re-run and a full
    re-read — the merged names land on one entity again, from the correction."""
    fake_embeddings(monkeypatch)
    _fake(monkeypatch)
    source = _seed_text(db, "Jessica Smith was mentioned.", "g2merge")
    smith = _admin_entity(db, "Person", "Jessica Smith", _unit("smith"))
    js = _admin_entity(db, "Person", "J. Smith", _unit("jsmith"))
    js_m = _assigned(db, source, "Person", "J. Smith", js, _unit("jsmith"))
    _assigned(db, source, "Person", "Jessica Smith", smith, _unit("smith"))

    body = client.post(
        f"/entities/{js}/merge",
        headers=admin_headers,
        json={"into": smith, "reason": "Same person"},
    )
    assert body.status_code == 200, body.text
    assert body.json()["merged_into"]["id"] == smith
    rows = db.execute(
        "SELECT action, target_key, payload->>'pair' FROM cmap.correction"
    ).fetchall()
    assert [(str(a), str(b), str(c)) for a, b, c in rows] == [
        ("merge", "j smith|Person", "jessica smith|Person")
    ]
    assert _entity_of(db, js_m) == smith
    assert (
        db.execute("SELECT 1 FROM cmap.entity WHERE id = %s", (js,)).fetchone() is None
    ), "the merged-away entity row must be gone"

    # Re-run: a fresh mention of a merged name is forced onto the destination.
    fresh = _mention(db, source, "Person", "J. Smith", _unit("jsmith2"))
    run_resolve()
    assert _entity_of(db, fresh) == smith

    # Full re-read: same names, every row id new — the merge re-forms one entity.
    _store_chunks(source, [])
    db.commit()
    assert db.execute("SELECT count(*) FROM cmap.entity").fetchone()[0] == 0
    reread = _seed_text(db, "Jessica Smith was mentioned.", "g2merge-reread")
    again_a = _mention(db, reread, "Person", "Jessica Smith", _unit("smith"))
    again_b = _mention(db, reread, "Person", "J. Smith", _unit("jsmith"))
    run_resolve()
    assert _entity_of(db, again_a) == _entity_of(db, again_b)


def test_cross_type_merge_correction_on_full_reread(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    fake_embeddings(monkeypatch)
    _fake(monkeypatch)
    # A full re-read starts with the correction and no entity rows.
    record_correction(
        db,
        target_kind="entity",
        target_key=entity_key("Bravo Gadget", "Product"),
        action="merge",
        payload={"pair": entity_key("Alpha Spec", "Artifact")},
    )
    source = _seed_text(db, "Alpha Spec and Bravo Gadget.", "cross-type-reread")
    artifact = _mention(db, source, "Artifact", "Alpha Spec", None)
    product = _mention(db, source, "Product", "Bravo Gadget", None)

    stats = run_resolve()

    assert stats["new"] == 1
    assert _entity_of(db, artifact) == _entity_of(db, product)


@pytest.mark.parametrize("action", ["reject", "split"])
def test_blocking_pair_cannot_share_wave_candidate(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    frontier_env,
    name_vectors: dict[str, list[float]],
    action: str,
) -> None:
    fake_embeddings(monkeypatch)
    first_name, second_name, candidate_name = "Alpha Widget", "Beta Kit", "Lineup"
    _fake(monkeypatch, same={first_name: candidate_name, second_name: candidate_name})
    shared_context = _unit("shared-context")
    candidate = _admin_entity(db, "Product", candidate_name, shared_context)
    for i in range(resolve_mod.SHORTLIST_K * 2 - 1):
        _admin_entity(db, "Product", f"Background {i}")
    candidate_vector = _unit("candidate-name")
    name_vectors[candidate_name] = candidate_vector
    name_vectors[first_name] = _at_cosine(candidate_vector, 0.75, "first-name")
    name_vectors[second_name] = _at_cosine(candidate_vector, 0.75, "second-name")
    record_correction(
        db,
        target_kind="entity",
        target_key=entity_key(first_name, "Product"),
        action=action,
        payload={"pair": entity_key(second_name, "Product")},
    )
    source = _seed_text(db, "Alpha Widget and Beta Kit.", f"wave-{action}")
    first = _mention(db, source, "Product", first_name, shared_context)
    second = _mention(db, source, "Product", second_name, shared_context)

    stats = run_resolve()

    assert stats["new"] == 1
    assert _entity_of(db, first) == candidate
    assert _entity_of(db, second) != candidate


def test_admin_merge_moves_references(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    """A merge moves functions, role rows and flow references onto the
    destination instead of letting the entity delete cascade or null them."""
    src = _admin_entity(db, "Person", "J. Smith")
    dest = _admin_entity(db, "Person", "Jessica Smith")
    role = _admin_entity(db, "Role", "Buyer")
    inferred_role = _admin_entity(db, "Role", "Reviewer")
    proc = _admin_entity(db, "Process", "Licensing approval")
    f1, f2 = (
        str(
            db.execute(
                "INSERT INTO cmap.function (key, name) VALUES (%s, %s) RETURNING id",
                (k, k),
            ).fetchone()[0]
        )
        for k in ("merge_f1", "merge_f2")
    )
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
        "VALUES (%s, %s, 0.75, 'admin'), (%s, %s, 1, 'auto'), (%s, %s, 0.25, 'auto')",
        (src, f1, src, f2, dest, f1),
    )
    db.execute(
        "INSERT INTO cmap.person_role_map (person_entity_id, role_entity_id, origin) "
        "VALUES (%s, %s, 'admin'), (%s, %s, 'extracted')",
        (src, role, dest, inferred_role),
    )
    flow = db.execute(
        "INSERT INTO cmap.process_flow (process_entity_id, title) "
        "VALUES (%s, 'Approval') RETURNING id",
        (proc,),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.flow_step (flow_id, ordinal, performer_entity_id, "
        "observed_person_entity_ids) VALUES (%s, 1, %s, ARRAY[%s, %s]::uuid[])",
        (flow, src, src, dest),
    )
    question = db.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids) "
        "VALUES ('Who approves?', 'Missing owner', ARRAY[%s]::uuid[]) RETURNING id",
        (src,),
    ).fetchone()[0]
    db.commit()

    body = client.post(
        f"/entities/{src}/merge", headers=admin_headers, json={"into": dest}
    )
    assert body.status_code == 200, body.text

    functions = db.execute(
        "SELECT function_id::text, weight, origin FROM cmap.entity_function WHERE entity_id = %s",
        (dest,),
    ).fetchall()
    assert set(functions) == {(f1, 0.75, "admin"), (f2, 1, "auto")}
    assert db.execute(
        "SELECT role_entity_id::text, origin FROM cmap.person_role_map "
        "WHERE person_entity_id = %s",
        (dest,),
    ).fetchone() == (role, "admin")
    step = db.execute(
        "SELECT performer_entity_id::text, observed_person_entity_ids::text[] "
        "FROM cmap.flow_step WHERE flow_id = %s",
        (flow,),
    ).fetchone()
    assert step == (dest, [dest])
    assert db.execute(
        "SELECT entity_ids::text[] FROM cmap.open_question WHERE id = %s", (question,)
    ).fetchone() == ([dest],)


def test_admin_merge_rejects_two_process_flows(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    src = _admin_entity(db, "Process", "Approval")
    dest = _admin_entity(db, "Process", "Licensing approval")
    db.execute(
        "INSERT INTO cmap.process_flow (process_entity_id, title) "
        "VALUES (%s, 'Approval'), (%s, 'Licensing approval')",
        (src, dest),
    )
    db.commit()

    body = client.post(
        f"/entities/{src}/merge", headers=admin_headers, json={"into": dest}
    )
    assert body.status_code == 409, body.text
    assert set(
        db.execute("SELECT process_entity_id::text FROM cmap.process_flow").fetchall()
    ) == {(src,), (dest,)}
    assert db.execute("SELECT 1 FROM cmap.correction").fetchone() is None


def test_admin_merge_rejects_cross_type_observed_person(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    src = _admin_entity(db, "Person", "J. Smith")
    dest = _admin_entity(db, "Role", "Buyer")
    proc = _admin_entity(db, "Process", "Approval")
    flow = db.execute(
        "INSERT INTO cmap.process_flow (process_entity_id, title) "
        "VALUES (%s, 'Approval') RETURNING id",
        (proc,),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.flow_step (flow_id, ordinal, observed_person_entity_ids) "
        "VALUES (%s, 1, ARRAY[%s]::uuid[])",
        (flow, src),
    )
    db.commit()

    body = client.post(
        f"/entities/{src}/merge", headers=admin_headers, json={"into": dest}
    )
    assert body.status_code == 409, body.text
    assert db.execute(
        "SELECT observed_person_entity_ids::text[] FROM cmap.flow_step WHERE flow_id = %s",
        (flow,),
    ).fetchone() == ([src],)
    assert db.execute("SELECT 1 FROM cmap.entity WHERE id = %s", (src,)).fetchone()


def test_never_merge_respected(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    client: Any,
    admin_headers: dict[str, str],
    frontier_env,
) -> None:
    """G2 gate: "these two are never the same" is respected on re-runs — a
    name the human separated is never merged into the other entity again."""
    fake_embeddings(monkeypatch)
    _fake(monkeypatch)
    source = _seed_text(db, "Jessica was mentioned.", "g2never")
    smith = _admin_entity(db, "Person", "Jessica Smith", _unit("jessica"))
    _alias(db, smith, "Person", "jessica")
    _assigned(db, source, "Person", "Jessica Smith", smith, _unit("jessica"))

    # Control: without the correction the name joins Smith — the alias and the
    # embedding both match, so the separation below is the correction's doing.
    control = _mention(db, source, "Person", "Jessica", _unit("jessica"))
    run_resolve()
    assert _entity_of(db, control) == smith
    db.execute("DELETE FROM cmap.mention WHERE id = %s", (control,))
    db.commit()

    jessica = _admin_entity(db, "Person", "Jessica", _unit("jessica"))
    _assigned(db, source, "Person", "Jessica", jessica, _unit("jessica"))
    body = client.post(
        f"/entities/{smith}/never-merge",
        headers=admin_headers,
        json={"other": jessica, "reason": "Two different people"},
    )
    assert body.status_code == 200, body.text
    rows = db.execute(
        "SELECT action, target_key, payload->>'pair' FROM cmap.correction"
    ).fetchall()
    assert [(str(a), str(b), str(c)) for a, b, c in rows] == [
        (
            "reject",
            entity_key("Jessica Smith", "Person"),
            entity_key("Jessica", "Person"),
        )
    ]

    for rerun in ("first", "second"):
        mention_id = _mention(db, source, "Person", "Jessica", _unit("jessica"))
        run_resolve()
        owner = _entity_of(db, mention_id)
        assert owner == jessica, f"never-merge ignored on the {rerun} run"
        assert owner != smith
        db.execute("DELETE FROM cmap.mention WHERE id = %s", (mention_id,))
        db.commit()


def test_split_reassigns_mentions(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    client: Any,
    admin_headers: dict[str, str],
    frontier_env,
) -> None:
    """G2 gate: a split reassigns the chosen mentions — and the separation
    holds on a resolution re-run."""
    fake_embeddings(monkeypatch)
    _fake(monkeypatch)
    source = _seed_text(db, "Jessica Smith was mentioned.", "g2split")
    smith = _admin_entity(db, "Person", "Jessica Smith", _unit("smith"))
    _alias(db, smith, "Person", "jessica smith")
    _alias(db, smith, "Person", "jess")
    keep_a = _assigned(db, source, "Person", "Jessica Smith", smith, _unit("smith"))
    keep_b = _assigned(db, source, "Person", "Jessica Smith", smith, _unit("smith"))
    move_a = _assigned(db, source, "Person", "Jess", smith, _unit("jess"))
    move_b = _assigned(db, source, "Person", "Jess", smith, _unit("jess"))

    body = client.post(
        f"/entities/{smith}/split",
        headers=admin_headers,
        json={
            "mention_ids": [move_a, move_b],
            "into": {"new_name": "Jess", "new_type": "Person"},
            "reason": "A different person",
        },
    )
    assert body.status_code == 200, body.text
    payload = body.json()
    dest = payload["destination"]["id"]
    assert payload["destination"]["name"] == "Jess"
    assert payload["moved"] == 2 and payload["warning"] is None
    rows = db.execute(
        "SELECT action, target_key, payload->>'pair' FROM cmap.correction"
    ).fetchall()
    assert [(str(a), str(b), str(c)) for a, b, c in rows] == [
        ("split", "jessica smith|Person", "jess|Person")
    ]
    owners = dict(
        db.execute(
            "SELECT id::text, entity_id::text FROM cmap.mention WHERE id = ANY(%s::uuid[])",
            ([keep_a, keep_b, move_a, move_b],),
        ).fetchall()
    )
    assert owners[keep_a] == owners[keep_b] == smith
    assert owners[move_a] == owners[move_b] == dest
    # A name only the moved mentions used follows the moved side.
    alias_owner = db.execute(
        "SELECT entity_id::text FROM cmap.entity_alias "
        "WHERE entity_type = 'Person' AND normalized_name = 'jess'",
    ).fetchone()
    assert alias_owner is not None and str(alias_owner[0]) == dest

    # Re-run: fresh mentions of each name go to their own side, never across.
    fresh_jess = _mention(db, source, "Person", "Jess", _unit("jess"))
    fresh_smith = _mention(db, source, "Person", "Jessica Smith", _unit("smith"))
    run_resolve()
    assert _entity_of(db, fresh_jess) == dest
    assert _entity_of(db, fresh_smith) == smith


def test_entity_admin_actions_write_corrections_and_require_admin(
    db: Any,
    client: Any,
    admin_headers: dict[str, str],
    user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    frontier_env,
) -> None:
    """Every admin entity action is admin-gated and writes its correction
    through the content-key scheme; rename, type and alias edits apply at once
    and merge into one in-force edit payload."""
    fake_embeddings(monkeypatch)
    _fake(monkeypatch)
    entity_id = _admin_entity(db, "Person", "Jessica Smith", _unit("smith"))
    for path, body in (
        (f"/entities/{entity_id}/rename", {"name": "Jess Smith"}),
        (f"/entities/{entity_id}/type", {"entity_type": "Role"}),
        (f"/entities/{entity_id}/alias", {"alias": "JS", "mode": "add"}),
    ):
        assert client.post(path, headers=user_headers, json=body).status_code == 403, (
            path
        )

    renamed = client.post(
        f"/entities/{entity_id}/rename",
        headers=admin_headers,
        json={"name": "Jess Smith", "reason": "She goes by Jess"},
    )
    assert renamed.status_code == 200, renamed.text
    row = db.execute(
        "SELECT canonical_name FROM cmap.entity WHERE id = %s", (entity_id,)
    ).fetchone()
    assert str(row[0]) == "Jess Smith"
    assert (
        db.execute(
            "SELECT 1 FROM cmap.entity_alias WHERE entity_id = %s "
            "AND normalized_name = 'jessica smith'",
            (entity_id,),
        ).fetchone()
        is not None
    ), "the pre-rename key must stay as an alias"

    typed = client.post(
        f"/entities/{entity_id}/type",
        headers=admin_headers,
        json={"entity_type": "Role"},
    )
    assert typed.status_code == 200, typed.text
    aliased = client.post(
        f"/entities/{entity_id}/alias",
        headers=admin_headers,
        json={"alias": "JS", "mode": "add"},
    )
    assert aliased.status_code == 200, aliased.text
    assert "js" in aliased.json()["aliases"]
    edit = db.execute(
        "SELECT target_key, payload FROM cmap.correction WHERE action = 'edit' "
        "ORDER BY at DESC, id DESC LIMIT 1"
    ).fetchone()
    assert str(edit[0]) == entity_key("Jess Smith", "Person")
    payload = dict(edit[1])
    assert payload["entity_type"] == "Role"
    assert payload["alias_add"] == ["js"]

    removed = client.post(
        f"/entities/{entity_id}/alias",
        headers=admin_headers,
        json={"alias": "JS", "mode": "remove"},
    )
    assert removed.status_code == 200, removed.text
    assert "js" not in removed.json()["aliases"]
    payload = dict(
        db.execute(
            "SELECT payload FROM cmap.correction WHERE action = 'edit' "
            "ORDER BY at DESC, id DESC LIMIT 1"
        ).fetchone()[0]
    )
    assert payload.get("alias_add") is None
    assert payload["alias_remove"] == ["js"]

    for path, body in (
        (f"/entities/{entity_id}/merge", {"into": entity_id}),
        (f"/entities/{entity_id}/never-merge", {"other": entity_id}),
    ):
        bad = client.post(path, headers=admin_headers, json=body)
        assert bad.status_code == 400, path


def test_whole_corpus_batch_takes_documents_before_mail(db: Any) -> None:
    """#768: a batch links uploaded documents before email and stops at its limit."""
    from brain.resolve.resolve import _load_unresolved

    mail = _seed_text(db, "Avery Mailperson replied.", "batch-mail")
    doc = _seed_text(db, "Avery Docperson reviews the audit.", "batch-doc")
    db.execute("UPDATE cmap.source SET origin = 'email' WHERE id = %s", (mail,))
    db.commit()
    mail_mention = _mention(db, mail, "Person", "Avery Mailperson", _unit("m"))
    doc_mention = _mention(db, doc, "Person", "Avery Docperson", _unit("d"))
    batch = _load_unresolved(db, limit=1)
    assert len(batch) == 1 and batch[0].id != mail_mention
    ids = [m.id for m in _load_unresolved(db)]
    assert ids.index(doc_mention) < ids.index(mail_mention)


def test_known_names_are_linked_without_waiting_for_a_batch(
    db: Any, frontier_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """70% of 6.6 million waiting mentions had a known name (2026-12-25)."""
    from brain.corrections import load_corrections
    from brain.resolve.index import EntityVectorCache

    monkeypatch.setattr(resolve_mod, "_known_after", [])
    monkeypatch.setattr(resolve_mod, "UNRESOLVED_PAGE_SOURCES", 1)
    sources = [_seed_text(db, f"Audit note {n}.", f"known-{n}") for n in range(2)]
    smith = _admin_entity(db, "Person", "Jessica Smith", _unit("jessica"))
    other = _admin_entity(db, "Person", "Avery Stone", _unit("avery"))
    for entity, name in ((smith, "Jessica Smith"), (other, "Avery Stone")):
        _alias(db, entity, "Person", normalize_name(name, "Person"))
    db.execute("UPDATE cmap.entity SET canonical_name = 'Avery Rock' WHERE id = %s", (other,))
    known = [_mention(db, s, "Person", "Jessica Smith", None) for s in sources]
    # Same name, other type; a name nobody knows; a name leading where a person forbade it.
    left = [
        _mention(db, sources[0], "Customer", "Jessica Smith", None),
        _mention(db, sources[0], "Person", "Robin Newname", None),
        _mention(db, sources[1], "Person", "Avery Stone", None),
    ]
    db.execute(
        "INSERT INTO cmap.correction (action, target_kind, target_key, payload) "
        "VALUES ('reject', 'entity', %s, jsonb_build_object('pair', %s::text))",
        (entity_key("Avery Stone", "Person"), entity_key("Avery Rock", "Person")),
    )
    db.commit()
    corrections = load_corrections(db)
    assert corrections.has_blocking_pair(entity_key("Avery Stone", "Person"))

    def link() -> int:
        stats: dict[str, int] = {}
        resolve_mod._link_known_names(corrections, EntityVectorCache(), stats)
        return stats["known_names"]

    # An earlier run stopped after the first source and the service restarted
    # since: this run goes on from there.
    first = min(sources)
    resolve_mod._save_known_after((0, first))
    resolve_mod._known_after.clear()
    assert link() == 1
    assert _entity_of(db, known[sources.index(first)]) == "None"
    # And starts over next time, also after a restart.
    assert resolve_mod._known_after == []
    resolve_mod._load_known_after()
    assert resolve_mod._known_after == []
    assert link() == 1
    assert {_entity_of(db, m) for m in known} == {smith}
    assert {_entity_of(db, m) for m in left} == {"None"}
    assert link() == 0


def _walk_two_merged_names(db: Any, stone_entity: str | None, *later: tuple[str, str]) -> list[str]:
    """Merge "Avery" with "Avery Stone", then ``later`` corrections, then walk one
    waiting mention of each; returns what they are linked to."""
    from brain.corrections import load_corrections, record_correction
    from brain.resolve.index import EntityVectorCache

    source = _seed_text(db, "Avery Stone wrote. Thanks, Avery.", "walk-merged")
    avery = _admin_entity(db, "Person", "Avery Stone", _unit("avery"))
    _alias(db, avery, "Person", "avery")
    if stone_entity is not None:
        entity = avery if stone_entity == "same" else _admin_entity(
            db, "Person", stone_entity, _unit("other")
        )
        _alias(db, entity, "Person", "avery stone")
    mentions = [_mention(db, source, "Person", name, None) for name in ("Avery", "Avery Stone")]
    for action, pair in (("merge", "avery stone|Person"), *later):
        record_correction(
            db, target_kind="entity", target_key="avery|Person", action=action,
            payload={"pair": pair},
        )
        db.commit()
    resolve_mod._link_known_names(load_corrections(db), EntityVectorCache(), {})
    names = {avery: "avery", "None": "waits"}
    return [names.get(_entity_of(db, mention), "other") for mention in mentions]


def test_the_walk_links_both_names_of_a_merge_that_lead_to_one_entity(
    db: Any, frontier_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """About 40,000 mentions of one person waited for a batch (2026-12-26)."""
    monkeypatch.setattr(resolve_mod, "_known_after", [])
    assert _walk_two_merged_names(db, "same") == ["avery", "avery"]


@pytest.mark.parametrize(
    ("stone_entity", "later"),
    [
        ("Avery Stone Junior", ()),  # the two names lead to two entities
        (None, ()),  # the other name leads nowhere yet
        ("same", (("merge", "avery rock|Person"),)),  # a second merge, not known yet
        ("same", (("split", "avery stone|Person"),)),  # the merge was taken back
    ],
)
def test_the_walk_leaves_an_unclear_merge_to_the_batch(
    db: Any,
    frontier_env,
    monkeypatch: pytest.MonkeyPatch,
    stone_entity: str | None,
    later: tuple[tuple[str, str], ...],
) -> None:
    monkeypatch.setattr(resolve_mod, "_known_after", [])
    assert _walk_two_merged_names(db, stone_entity, *later)[0] == "waits"


def test_the_walk_links_a_merged_name_kept_apart_from_something_else(
    db: Any, frontier_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resolve_mod, "_known_after", [])
    linked = _walk_two_merged_names(db, "same", ("reject", "avery rock|Person"))
    assert linked == ["avery", "avery"]


def test_a_correction_slows_only_the_names_it_concerns(
    db: Any, frontier_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One product split off "Peanuts" made every mention of the licensor wait (#3071)."""
    from brain.corrections import load_corrections, record_correction
    from brain.resolve.index import EntityVectorCache

    monkeypatch.setattr(resolve_mod, "_known_after", [])
    source = _seed_text(db, "Peanuts approved the Peanuts Planter.", "walk-split")
    licensor = _admin_entity(db, "Licensor", "Peanuts", _unit("peanuts"))
    planter = _admin_entity(db, "Product", "Peanuts Planter", _unit("planter"))
    name, thing = (normalize_name(n, "Licensor") for n in ("Peanuts", "Peanuts Planter"))
    _alias(db, licensor, "Licensor", name)
    record_correction(
        db, target_kind="entity", target_key=f"{name}|Licensor", action="split",
        payload={"pair": f"{thing}|Licensor"},
    )
    frequent = _mention(db, source, "Licensor", "Peanuts", None)
    split_off = _mention(db, source, "Licensor", "Peanuts Planter", None)
    db.commit()

    def walk() -> list[str]:
        resolve_mod._link_known_names(load_corrections(db), EntityVectorCache(), {})
        return [_entity_of(db, m) for m in (frequent, split_off)]

    # Even when the planter's name still leads to the licensor by mistake.
    _alias(db, licensor, "Licensor", thing)
    db.commit()
    assert walk()[1] == "None"
    # Once it leads to the product, both take the fast route.
    db.execute(
        "UPDATE cmap.entity_alias SET entity_id = %s WHERE normalized_name = %s", (planter, thing)
    )
    db.commit()
    assert walk() == [licensor, planter]


def test_known_names_are_linked_when_the_model_refuses(
    db: Any, frontier_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A provider refused every call on 2026-12-25 and all linking stopped (#768)."""
    monkeypatch.setattr(resolve_mod, "_known_after", [])
    source = _seed_text(db, "Audit note.", "model-refuses")
    smith = _admin_entity(db, "Person", "Jessica Smith", _unit("jessica"))
    _alias(db, smith, "Person", normalize_name("Jessica Smith", "Person"))
    known = _mention(db, source, "Person", "Jessica Smith", None)

    def refused(*_args: Any, **_kwargs: Any) -> int:
        raise resolve_mod.ResolveError("provider returned HTTP 402")

    monkeypatch.setattr(resolve_mod, "_resolve_batch", refused)
    # The job still fails, so that it is seen and tried again.
    with pytest.raises(resolve_mod.ResolveError, match="HTTP 402"):
        run_resolve()
    assert _entity_of(db, known) == smith


def test_an_unfinished_walk_goes_on_before_the_batch(
    db: Any, frontier_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On 2026-12-25 restarts kept landing in the batch, so the walk stood still."""
    source = _seed_text(db, "Audit note.", "walk-first")
    smith = _admin_entity(db, "Person", "Jessica Smith", _unit("jessica"))
    _alias(db, smith, "Person", normalize_name("Jessica Smith", "Person"))
    known = _mention(db, source, "Person", "Jessica Smith", None)
    monkeypatch.setattr(resolve_mod, "_known_after", [])
    seen: list[str] = []

    def restarted(*_args: Any, **_kwargs: Any) -> int:
        seen.append(_entity_of(db, known))
        raise KeyboardInterrupt

    monkeypatch.setattr(resolve_mod, "_resolve_batch", restarted)
    # No walk is open: the batch comes first.
    with pytest.raises(KeyboardInterrupt):
        run_resolve()
    # A walk is open, and only the database knows it after a restart.
    resolve_mod._save_known_after((0, ""))
    resolve_mod._known_after.clear()
    with pytest.raises(KeyboardInterrupt):
        run_resolve()
    assert seen == ["None", smith]


def test_awaited_descriptions_are_written_before_an_open_walk(
    db: Any, frontier_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Topic reports wait for them, and a restart can come before a run ends (#1921)."""
    fake = _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    monkeypatch.setattr(resolve_mod, "_known_after", [])
    source = _seed_text(db, "artwork log, sample log, press log", "describe-first")
    entities: list[str] = []
    for name in ("artwork log", "sample log", "press log"):
        entity = _admin_entity(db, "System", name, _unit(name))
        entities.append(entity)
        mention = _mention(db, source, "System", name, None)
        db.execute(
            "UPDATE cmap.mention SET entity_id = %s WHERE id = %s", (entity, mention)
        )
    db.execute("UPDATE cmap.entity SET described_at_count = 0")
    db.execute(
        "INSERT INTO cmap.community (level, entity_ids, graph_version, incomplete) "
        "VALUES (0, %s::uuid[], 1, true)",
        (entities[:2],),
    )
    db.commit()
    walks: list[int] = []

    def cut_off(*_args: Any, **_kwargs: Any) -> None:
        walks.append(len(fake.describe_prompts))
        raise KeyboardInterrupt

    def refused(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise resolve_mod.ResolveError("call not sent: today's stop is reached")

    def run(limit: int) -> None:
        monkeypatch.setattr(resolve_mod, "DESCRIBE_BEFORE_WALK", limit)
        resolve_mod._known_after[:] = [(3, "")]
        with pytest.raises(KeyboardInterrupt):
            run_resolve()

    monkeypatch.setattr(resolve_mod, "_link_known_names", cut_off)
    run(1)
    # A refusal does not keep the walk from going on.
    monkeypatch.setattr(resolve_mod, "_post_chat", refused)
    run(5)
    # The one no report waits for is left to the end of a run.
    monkeypatch.setattr(resolve_mod, "_post_chat", fake)
    run(5)
    assert walks == [1, 1, 2]


def test_a_common_name_is_described_from_a_bounded_number_of_shared_mentions(
    db: Any, frontier_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reading every mention of a common name timed out (#1921).

    Hidden mentions do not count toward the limit: a name whose first ones are
    all hidden still has shared quotes, and keeps its text until it is rewritten.
    """
    fake = _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    monkeypatch.setattr(resolve_mod, "DESCRIBE_MAX_MENTIONS", 2)
    hidden = _seed_text(db, "artwork log, hidden copy", "common-hidden")
    shared = _seed_text(db, "artwork log, shared copy", "common-shared")
    entity = _admin_entity(db, "System", "artwork log", _unit("artwork log"))
    for source, label in ((hidden, "hidden"), (shared, "shared")):
        for index in range(5):
            mention = _mention(
                db, source, "System", "artwork log", None, f"{label} quote {index}"
            )
            db.execute(
                "UPDATE cmap.mention SET entity_id = %s WHERE id = %s",
                (entity, mention),
            )
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s", (hidden,)
    )
    db.execute(
        "UPDATE cmap.entity SET mention_count = 10, description = 'Kept.', "
        "described_at_count = 0, rewrite_sources = %s::uuid[]",
        ([shared],),
    )
    db.commit()

    run_resolve()

    (prompt,) = fake.describe_prompts
    assert prompt.count("shared quote") == 2
    assert "hidden quote" not in prompt
    assert db.execute(
        "SELECT description, described_at_count, rewrite_sources FROM cmap.entity"
    ).fetchone() == ("Described.", 10, None)
    assert db.execute("SELECT description_sources::text[] FROM cmap.entity").fetchone()[
        0
    ] == [str(shared)]


def test_the_model_sees_how_often_each_name_is_used(
    db: Any, frontier_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From a bare list it renamed "swatch" to "Glitter and Foil Swatches", used once (#520)."""
    fake = _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    source = _seed_text(db, "artwork log", "name-counts")
    entity = _admin_entity(db, "System", "artwork log", _unit("artwork log"))
    names = ["artwork log for foil", "artwork log", "log", "artwork log"]
    for index, name in enumerate(names):
        mention = _mention(db, source, "System", name, None, f"quote {index}")
        db.execute("UPDATE cmap.mention SET entity_id = %s WHERE id = %s", (entity, mention))
    db.execute("UPDATE cmap.entity SET mention_count = 4, described_at_count = 0")
    db.commit()

    run_resolve()

    (prompt,) = fake.describe_prompts
    assert '{"artwork log": 2, "artwork log for foil": 1, "log": 1}' in prompt


def test_repeated_quotes_count_for_names_but_appear_only_once(
    db: Any, frontier_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    source = _seed_text(db, "artwork log", "repeated-quotes")
    entity = _admin_entity(db, "System", "artwork log", _unit("artwork log"))
    mentions = [("artwork log", "Use the artwork log.")] * 50 + [
        ("foil log", "Open the foil log."),
        ("foil log", "Check the foil log."),
    ]
    for name, quote in mentions:
        mention = _mention(db, source, "System", name, None, quote)
        db.execute("UPDATE cmap.mention SET entity_id = %s WHERE id = %s", (entity, mention))
    db.execute("UPDATE cmap.entity SET mention_count = 52, described_at_count = 0")
    db.commit()

    run_resolve()

    (prompt,) = fake.describe_prompts
    assert '{"artwork log": 50, "foil log": 2}' in prompt
    for _, quote in set(mentions):
        assert prompt.count(quote) == 1


def test_new_names_get_in_when_restarts_keep_cutting_the_walk(
    db: Any, frontier_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every try is cut off in the walk; the second one takes its batch first."""
    monkeypatch.setattr(resolve_mod, "_known_after", [])
    resolve_mod._save_known_after((0, ""))
    steps: list[str] = []

    def batch(*_args: Any, **_kwargs: Any) -> int:
        steps.append("batch")
        return resolve_mod.RESOLVE_BATCH_MENTIONS

    def cut_off(*_args: Any, **_kwargs: Any) -> None:
        steps.append("walk")
        raise KeyboardInterrupt

    monkeypatch.setattr(resolve_mod, "_resolve_batch", batch)
    monkeypatch.setattr(resolve_mod, "_link_known_names", cut_off)
    for attempts in (1, 2, 3):
        with pytest.raises(KeyboardInterrupt):
            handle_resolve({"payload": {}, "attempts": attempts})
    assert steps == ["walk", "batch", "walk", "walk"]
    resolve_mod._save_known_after(None)  # no open walk for the tests after this


@pytest.fixture()
def rare_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """As on the live database, where start-up has built the two indexes."""
    monkeypatch.setattr(resolve_mod, "_known_after", [])
    for module in (waiting, resolve_mod):
        monkeypatch.setattr(module, "rare_names_may_wait", lambda: True)


def _mail(db: Any, text: str, tag: str) -> str:
    source_id = _seed_text(db, text, tag)
    db.execute("UPDATE cmap.source SET origin = 'email' WHERE id = %s", (source_id,))
    db.commit()
    return source_id


def _due(db: Any) -> bool:
    return (
        db.execute(
            f"SELECT 1 FROM cmap.mention m WHERE {waiting.MENTION_DUE} LIMIT 1"
        ).fetchone()
        is not None
    )


def test_bulk_walk_leaves_rare_spellings_for_matching(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, rare_wait: None
) -> None:
    _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    entity = _admin_entity(db, "System", "ClickUp")
    _alias(db, entity, "System", "clickup")
    mail = _mail(db, "Click Up", "rare-spacing")
    mention = _mention(db, mail, "System", "Click Up", None)
    resolve_mod._link_known_names(
        resolve_mod.load_corrections(db), resolve_mod.get_entity_vector_cache(), {}
    )
    run_resolve()
    assert _entity_of(db, mention) == entity


@pytest.mark.parametrize("exact_alias", [False, True])
def test_merge_releases_a_waiting_name_for_ordinary_matching(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, rare_wait: None,
    exact_alias: bool,
) -> None:
    _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    mail = _mail(db, "Task board", "rare-correction")
    mention = _mention(db, mail, "System", "Task board", None)
    assert run_resolve()["names_waiting"] == 1
    entity = _admin_entity(db, "System", "ClickUp")
    _alias(db, entity, "System", "clickup")
    if exact_alias:
        other = _admin_entity(db, "System", "Old board")
        _alias(db, other, "System", "task board")
    record_correction(
        db, target_kind="entity", target_key=entity_key("Task board", "System"),
        action="merge", payload={"pair": entity_key("ClickUp", "System")},
    )
    db.commit()
    assert run_resolve()["names_waiting"] == 0
    assert _entity_of(db, mention) == entity


@pytest.mark.parametrize("last_origin", ["email", "clickup", "teams_chat", None])
def test_a_rare_name_from_email_waits_until_it_matters(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    frontier_env,
    rare_wait: None,
    last_origin: str | None,
) -> None:
    """#768: 64% of the new names occur once, nearly all in email."""
    fake = _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    mail = _mail(db, "0.18mm paper for Avery Gifts", "rare-mail")
    rare = _mention(db, mail, "Metric", "0.18mm paper", _unit("paper"))
    customer = _mention(db, mail, "Customer", "Avery Gifts", _unit("avery"))
    stats = run_resolve()
    assert (stats["set_aside"], stats["names_waiting"]) == (1, 1)
    assert _entity_of(db, rare) == "None"
    assert _entity_of(db, customer) != "None"  # once is enough for a customer
    assert not _due(db)

    # It has cost nothing, and asking again costs nothing either.
    assert run_resolve()["names_waiting"] == 1
    assert fake.judge_prompts == fake.describe_prompts == []

    later = _mail(db, "0.18mm paper again", "rare-later")
    db.execute(
        "UPDATE cmap.source SET origin = %s WHERE id = %s", (last_origin, later)
    )
    db.commit()
    new = [_mention(db, later, "Metric", "0.18mm paper", _unit("paper"))]
    if last_origin == "email":
        run_resolve()
        assert _entity_of(db, new[0]) == "None"  # twice is still rare
        new.append(_mention(db, later, "Metric", "0.18mm paper", _unit("paper")))
    assert run_resolve()["names_waiting"] == 0
    linked = {_entity_of(db, mention) for mention in (rare, *new)}
    assert len(linked) == 1 and linked != {"None"}
    assert db.execute(
        "SELECT count(*) FROM cmap.mention WHERE waits_since IS NOT NULL"
    ).fetchone() == (0,)


CLOSED = [
    "retracted_at = now()",
    "visibility_scope = 'quarantined'",
    "visibility_scope = 'restricted', allowed_employee_ids = ARRAY[gen_random_uuid()]",
    "visibility_scope = 'restricted', quarantine_reason = 'private_paper'",
    "read_state = 'skipped', read_error = 'skipped:email_text'",  # its email did not allow it
]


@pytest.mark.parametrize("closed", CLOSED)
def test_names_in_a_closed_paper_are_not_linked(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, rare_wait: None, closed: str
) -> None:
    """An entity is shown to all staff, so a private paper must not make one."""
    fake = _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    paper = _seed_text(db, "payroll", "closed-paper")
    note = _seed_text(db, "note", "open-note")
    db.execute(f"UPDATE cmap.source SET {closed} WHERE id = %s", (paper,))
    db.commit()
    new = [
        _mention(db, paper, "System", "secret ledger", _unit("s"), quote=f"private {n}")
        for n in range(3)
    ]
    known = _mention(db, paper, "System", "artwork log", _unit("x"))
    shared = _mention(db, note, "System", "artwork log", _unit("x"))

    run_resolve()
    resolve_mod._link_known_names(
        resolve_mod.load_corrections(db), resolve_mod.get_entity_vector_cache(), {}
    )
    resolve_mod.resolve_source(paper)
    assert _entity_of(db, shared) != "None"
    assert {_entity_of(db, mention) for mention in (*new, known)} == {"None"}
    assert db.execute("SELECT count(*) FROM cmap.entity").fetchone() == (1,)
    assert not waiting.names_are_due(db) and not waiting.names_are_due(db, paper)
    assert not any("private" in prompt for prompt in fake.describe_prompts)

    db.execute(
        "UPDATE cmap.source SET retracted_at = NULL, visibility_scope = 'workspace', "
        "quarantine_reason = NULL, read_error = NULL WHERE id = %s",
        (paper,),
    )
    db.commit()
    assert waiting.names_are_due(db) and waiting.names_are_due(db, paper)
    db.commit()
    run_resolve()
    assert _entity_of(db, known) == _entity_of(db, shared)
    assert len({_entity_of(db, mention) for mention in new} - {"None"}) == 1


def test_a_file_with_very_many_new_names_is_logged_before_matching(
    monkeypatch: pytest.MonkeyPatch, db: Any, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(waiting, "MANY_NAMES", 2)
    sheet = _seed_text(db, "tariff list", "many-names")
    entity = _admin_entity(db, "System", "ClickUp")
    _alias(db, entity, "System", "clickup")
    for name in ("clickup", "alpha", "alpha", "beta"):
        _mention(db, sheet, "System", name, None)
    assert waiting.warn_of_many_names(sheet) == 2 and not caplog.records
    _mention(db, sheet, "System", "gamma", None)
    assert waiting.warn_of_many_names(sheet) == 3
    assert [r.getMessage() for r in caplog.records] == [
        f"source {sheet} brings 3 new names to match"
    ]


def test_a_paper_closed_during_the_batch_is_not_linked(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    paper = _seed_text(db, "payroll", "closed-meanwhile")
    mention = _mention(db, paper, "System", "secret ledger", _unit("s"))
    load = resolve_mod._load_unresolved

    def _then_close(*args: Any, **kwargs: Any) -> Any:
        mentions = load(*args, **kwargs)
        db.execute(
            "UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s",
            (paper,),
        )
        db.commit()
        return mentions

    monkeypatch.setattr(resolve_mod, "_load_unresolved", _then_close)
    run_resolve()
    assert _entity_of(db, mention) == "None"
    assert db.execute("SELECT count(*) FROM cmap.entity").fetchone() == (0,)


def test_a_closed_paper_does_not_make_a_name_frequent(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, rare_wait: None
) -> None:
    _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    paper = _seed_text(db, "payroll", "closed-votes")
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s", (paper,)
    )
    db.commit()
    for _ in range(3):
        _mention(db, paper, "Metric", "0.18mm paper", _unit("p"))
    mail = _mail(db, "0.18mm paper", "one-open-mail")
    rare = _mention(db, mail, "Metric", "0.18mm paper", _unit("p"))
    assert run_resolve()["names_waiting"] == 1
    assert _entity_of(db, rare) == "None"


def test_nothing_waits_before_its_indexes_are_built(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    for name in ("mention_due_chunk_idx", "mention_waiting_name_idx"):
        db.execute(f"DROP INDEX IF EXISTS cmap.{name}")
    db.commit()
    mail = _mail(db, "0.18mm paper", "rare-no-index")
    rare = _mention(db, mail, "Metric", "0.18mm paper", _unit("paper"))
    run_resolve()
    assert _entity_of(db, rare) != "None"


def test_descriptions_wait_while_known_names_are_linked(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """A name is described again whenever its mentions double."""
    fake = _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    monkeypatch.setattr(resolve_mod, "_known_after", [(3, "")])
    # The walk stays unfinished, as one over many sources does.
    monkeypatch.setattr(resolve_mod, "_link_known_names", lambda *_args: None)
    source = _seed_text(db, "artwork log three times", "describe-later")
    for index in range(3):
        _mention(db, source, "System", "artwork log", _unit("x"), quote=f"q {index}")
    stats = run_resolve()
    assert stats["described"] == 0
    assert stats["more_pending"] == 1
    # A text marked for rewriting does not wait (#1921).
    db.execute("UPDATE cmap.entity SET described_at_count = 0")
    db.commit()
    assert run_resolve()["described"] == 1
    db.execute("UPDATE cmap.entity SET described_at_count = NULL")
    db.commit()
    # A retry that starts with an empty batch still finishes the walk.
    monkeypatch.setattr(
        resolve_mod, "_link_known_names", lambda *_args: resolve_mod._known_after.clear()
    )
    stats = run_resolve(walk_first=False)
    assert stats["described"] == 1 and stats["more_pending"] == 0
    assert len(fake.describe_prompts) == 2


def test_a_gone_candidate_or_mention_is_skipped(db: Any, frontier_env) -> None:
    """#1921: the judge runs outside the entity lock, so what it chose can vanish."""
    source = _seed_text(db, "Sample room booking and sample room review.", "gone")
    kept_id = str(
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name) "
            "VALUES ('Process', 'Sample Room') RETURNING id"
        ).fetchone()[0]
    )
    db.commit()
    gone_entity = str(uuid.uuid4())
    gone_mention = str(uuid.uuid4())
    lost = _mention(db, source, "Process", "room booking", None)
    linked = _mention(db, source, "Process", "sample room review", None)

    def mention(mention_id: str, surface: str) -> resolve_mod.Mention:
        return resolve_mod.Mention(
            mention_id, "Process", surface, surface, None, surface, "", False
        )

    resolve_mod._commit_wave(
        [
            (mention(lost, "room booking"), "judge", gone_entity),
            (mention(linked, "sample room review"), "judge", kept_id),
        ],
        [],
        [
            (lost, gone_entity, True, "gone candidate"),
            (gone_mention, kept_id, False, "gone mention"),
            (linked, kept_id, True, "both exist"),
        ],
        {},
        MagicMock(),
        MagicMock(),
        None,
        set(),
        {},
    )
    db.commit()
    rows = db.execute(
        "SELECT mention_id::text FROM cmap.resolve_decision"
    ).fetchall()
    assert [r[0] for r in rows] == [linked]
    assert _entity_of(db, linked) == kept_id
    assert _entity_of(db, lost) == "None"


def _two_sources(db: Any) -> tuple[str, str]:
    """One entity named by a source that stays and one that will be withdrawn."""
    kept = _seed_text(db, "artwork log kept", "kept-1921")
    gone = _seed_text(db, "artwork log secret", "gone-1921")
    for index in range(2):
        _mention(db, kept, "System", "artwork log", _unit("x"), quote=f"kept {index}")
    _mention(db, gone, "System", "artwork log", _unit("x"), quote="WITHDRAWN words")
    return kept, gone


def _described(db: Any) -> tuple[str | None, int | None]:
    return db.execute(
        "SELECT description, described_at_count FROM cmap.entity"
    ).fetchone()


def _descriptions_translated(db: Any) -> int:
    return db.execute(
        "SELECT count(*) FROM cmap.translation "
        "WHERE kind = 'entity' AND field = 'description' "
        "AND ref_id IN (SELECT id FROM cmap.entity)"
    ).fetchone()[0]


def test_withdrawal_clears_a_shared_description_and_rewrites_it_from_live_quotes(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """#1921: one live mention elsewhere does not make the old text safe."""
    fake = _fake(monkeypatch, names={"System": "Artwork Log"})
    fake_embeddings(monkeypatch)
    _kept, gone = _two_sources(db)
    run_resolve()
    assert _described(db)[0]
    assert _descriptions_translated(db)

    retract_or_delete_source_data(db, [gone])
    db.commit()
    assert _described(db) == (None, 0)
    assert _descriptions_translated(db) == 0

    run_resolve()
    assert len(fake.describe_prompts) == 2
    assert "WITHDRAWN" not in fake.describe_prompts[-1]
    description, count = _described(db)
    assert description and count


def _run_orphan_jobs(db: Any) -> int:
    jobs = db.execute(
        "DELETE FROM cmap.job WHERE kind = 'entity_orphans' RETURNING payload"
    ).fetchall()
    db.commit()
    for (payload,) in jobs:
        handle_entity_orphans({"payload": payload})
    db.commit()
    return len(jobs)


@pytest.mark.parametrize("hard_delete", [False, True])
def test_withdrawing_the_only_source_leaves_nothing_waiting(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, hard_delete: bool
) -> None:
    fake = _fake(monkeypatch, names={"System": "Artwork Log"})
    fake_embeddings(monkeypatch)
    kept, gone = _two_sources(db)
    run_resolve()
    retract_or_delete_source_data(db, [kept, gone], hard_delete=hard_delete)
    db.commit()
    # The withdrawal only clears; its job decides there is nothing to wait for.
    assert _described(db) == (None, 0)
    assert _descriptions_translated(db) == 0
    assert _run_orphan_jobs(db) == 1
    assert _described(db) == (None, None)
    run_resolve()
    assert len(fake.describe_prompts) == 1


def test_the_orphan_job_keeps_an_entity_with_a_shared_source_waiting(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    _fake(monkeypatch, names={"System": "Artwork Log"})
    fake_embeddings(monkeypatch)
    _kept, gone = _two_sources(db)
    run_resolve()
    retract_or_delete_source_data(db, [gone])
    db.commit()
    assert _run_orphan_jobs(db) == 1
    assert _described(db) == (None, 0)


def test_an_orphan_job_naming_sources_clears_and_queues_the_check(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    _fake(monkeypatch, names={"System": "Artwork Log"})
    fake_embeddings(monkeypatch)
    _kept, gone = _two_sources(db)
    run_resolve()
    handle_entity_orphans({"payload": {"source_ids": [gone]}})
    db.commit()
    assert _described(db) == (None, 0)
    assert _run_orphan_jobs(db) == 1


def test_an_entity_already_waiting_is_not_written_again(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """Each write rebuilds the entity's search indexes; popular names recur."""
    _fake(monkeypatch, names={"System": "Artwork Log"})
    fake_embeddings(monkeypatch)
    kept, gone = _two_sources(db)
    run_resolve()
    retract_or_delete_source_data(db, [gone])
    db.commit()
    version = db.execute("SELECT xmin::text FROM cmap.entity").fetchall()
    retract_or_delete_source_data(db, [kept])
    db.commit()
    assert db.execute("SELECT xmin::text FROM cmap.entity").fetchall() == version
    _run_orphan_jobs(db)
    assert _described(db) == (None, None)


def test_a_timed_out_cleanup_rolls_the_whole_withdrawal_back(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """A source is never left withdrawn while its descriptions stay in use."""
    _fake(monkeypatch, names={"System": "Artwork Log"})
    fake_embeddings(monkeypatch)
    _kept, gone = _two_sources(db)
    run_resolve()
    before = _described(db)
    db.execute(
        "CREATE OR REPLACE FUNCTION cmap.slow_1921() RETURNS trigger LANGUAGE plpgsql "
        "AS 'BEGIN PERFORM pg_sleep(1); RETURN NEW; END'"
    )
    db.execute(
        "CREATE TRIGGER slow_1921 BEFORE UPDATE ON cmap.entity "
        "FOR EACH ROW EXECUTE FUNCTION cmap.slow_1921()"
    )
    db.commit()
    try:
        with pytest.raises(psycopg.errors.QueryCanceled), db.transaction():
            db.execute("SET LOCAL cmap.orphan_ms = '50'")
            retract_or_delete_source_data(db, [gone])
    finally:
        db.rollback()
        db.execute("DROP TRIGGER slow_1921 ON cmap.entity")
        db.execute("DROP FUNCTION cmap.slow_1921()")
        db.commit()
    assert db.execute(
        "SELECT retracted_at IS NULL FROM cmap.source WHERE id = %s", (gone,)
    ).fetchone() == (True,)
    assert _described(db) == before
    assert _descriptions_translated(db)
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'entity_orphans'"
    ).fetchone() == (0,)


@pytest.mark.parametrize("hard_delete", [False, True])
def test_a_withdrawal_during_the_describe_call_discards_the_answer(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, hard_delete: bool
) -> None:
    fake = _fake(monkeypatch, names={"System": "Artwork Log"})
    fake_embeddings(monkeypatch)
    _kept, gone = _two_sources(db)

    def withdraw_first(messages: Any, *args: Any, **kwargs: Any) -> Any:
        answer = fake(messages, *args, **kwargs)
        if fake.describe_prompts and "WITHDRAWN" in str(messages[-1]["content"]):
            with get_pool().connection() as conn:
                retract_or_delete_source_data(conn, [gone], hard_delete=hard_delete)
                conn.commit()
        return answer

    monkeypatch.setattr(resolve_mod, "_post_chat", withdraw_first)
    run_resolve()
    assert _described(db) == (None, 0)
    assert _descriptions_translated(db) == 0


@pytest.mark.parametrize(
    "exclude",
    [
        "UPDATE cmap.source SET visibility_scope = 'quarantined' WHERE id = %s",
        "UPDATE cmap.source SET map_eligible = false WHERE id = %s",
    ],
)
def test_a_description_never_reads_a_source_reports_may_not(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, exclude: str
) -> None:
    fake = _fake(monkeypatch, names={"System": "Artwork Log"})
    fake_embeddings(monkeypatch)
    _kept, gone = _two_sources(db)
    run_resolve()  # links both; a closed source's names are not linked later
    db.execute(exclude, (gone,))
    db.execute("UPDATE cmap.entity SET described_at_count = 0")
    db.commit()
    fake.describe_prompts.clear()
    run_resolve()
    assert len(fake.describe_prompts) == 1
    assert "WITHDRAWN" not in fake.describe_prompts[0]


def test_a_waiting_entity_that_loses_its_last_shared_source_leaves_the_reports(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """#1921: it can never be described, so no report may wait for it."""
    fake = _fake(monkeypatch, names={"System": "Artwork Log"})
    fake_embeddings(monkeypatch)
    kept, gone = _two_sources(db)
    run_resolve()
    retract_or_delete_source_data(db, [gone])
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'quarantined' WHERE id = %s", (kept,)
    )
    db.commit()
    assert _described(db) == (None, 0)
    assert _load_entities(db) == []
    run_resolve()
    assert len(fake.describe_prompts) == 1


def test_a_gone_mention_leaves_no_record_or_alias(db: Any, frontier_env) -> None:
    """#1993: deleted evidence must not name an entity."""
    source = _seed_text(db, "Sample room booking and sample room review.", "gone-2")
    kept_id = str(
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name) "
            "VALUES ('Process', 'Sample Room') RETURNING id"
        ).fetchone()[0]
    )
    db.commit()
    follower = _mention(db, source, "Process", "room booking", None)

    def mention(mention_id: str, surface: str) -> resolve_mod.Mention:
        return resolve_mod.Mention(
            mention_id, "Process", surface, surface, None, surface, "", False
        )

    def gone(surface: str) -> resolve_mod.Mention:
        return mention(str(uuid.uuid4()), surface)

    resolve_mod._commit_wave(
        [(gone("vanished assignment"), "judge", kept_id)],
        [
            (gone("vanished alone"), []),
            (gone("room booking"), [mention(follower, "room booking")]),
        ],
        [],
        {},
        MagicMock(),
        MagicMock(),
        None,
        set(),
        {},
    )
    db.commit()
    names = db.execute("SELECT canonical_name FROM cmap.entity ORDER BY 1").fetchall()
    assert [r[0] for r in names] == ["Room Booking", "Sample Room"]
    aliases = db.execute("SELECT normalized_name FROM cmap.entity_alias").fetchall()
    assert [r[0] for r in aliases] == ["room booking"]
    assert _entity_of(db, follower) not in ("None", kept_id)


def test_a_mention_linked_meanwhile_is_left_alone(db: Any, frontier_env) -> None:
    """#1152: an interview answer's resolve can link a mention first."""
    source = _seed_text(db, "Sample room booking.", "linked-first")
    owner = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) "
        "VALUES ('Process', 'Sample Room') RETURNING id"
    ).fetchone()[0]
    linked = _mention(db, source, "Process", "room booking", None)
    db.execute("UPDATE cmap.mention SET entity_id = %s WHERE id = %s", (owner, linked))
    db.commit()
    leader = resolve_mod.Mention(
        linked, "Process", "room booking", "room booking", None, "q", "", False
    )
    stats: dict[str, int] = {}
    resolve_mod._commit_wave(
        [], [(leader, [])], [], {}, MagicMock(), MagicMock(), None, set(), stats
    )
    db.commit()
    assert stats == {}
    assert db.execute("SELECT count(*) FROM cmap.entity").fetchone() == (1,)
    assert db.execute("SELECT count(*) FROM cmap.entity_alias").fetchone() == (0,)


def test_a_reread_during_the_describe_call_discards_the_answer(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """#1152: the source stays, but the quotes the text came from are gone."""
    fake = _fake(monkeypatch, names={"System": "Artwork Log"})
    fake_embeddings(monkeypatch)
    _two_sources(db)

    def reread_first(messages: Any, *args: Any, **kwargs: Any) -> Any:
        answer = fake(messages, *args, **kwargs)
        if len(fake.describe_prompts) == 1:
            with get_pool().connection() as conn:
                conn.execute("DELETE FROM cmap.mention WHERE quote = 'WITHDRAWN words'")
                conn.commit()
        return answer

    monkeypatch.setattr(resolve_mod, "_post_chat", reread_first)
    run_resolve()
    assert "WITHDRAWN" in fake.describe_prompts[0]
    assert _described(db)[1] is None, "still waiting for a fresh description"
    assert _descriptions_translated(db) == 0


def _described_pair(db: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[str, list[str]]:
    """One source naming two described entities; returns it and their ids in order."""
    _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    gone = _seed_text(db, "artwork log and swatch book", "large-1921")
    _mention(db, gone, "System", "artwork log", _unit("x"))
    _mention(db, gone, "System", "swatch book", _unit("y"))
    run_resolve()
    db.execute("UPDATE cmap.entity SET description = 'old', described_at_count = 2")
    db.commit()
    ids = db.execute("SELECT id::text FROM cmap.entity ORDER BY id::text").fetchall()
    assert len(ids) == 2
    return gone, [r[0] for r in ids]


def _texts(db: Any) -> list[str | None]:
    rows = db.execute(
        "SELECT description FROM cmap.entity ORDER BY id::text"
    ).fetchall()
    db.rollback()
    return [r[0] for r in rows]


@pytest.mark.parametrize("large", [True, False])
def test_only_a_large_source_is_cleared_ahead_of_its_withdrawal(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, large: bool
) -> None:
    gone, _ids = _described_pair(db, monkeypatch)
    if large:
        monkeypatch.setattr(retract, "PRECLEAR_OVER", 1)
    retract_or_delete_source_data(db, [gone])
    db.rollback()
    # Cleared ahead stays cleared; a small source changes only with its withdrawal.
    assert _texts(db) == ([None, None] if large else ["old", "old"])


def test_pre_clearing_stopped_halfway_goes_on(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    gone, ids = _described_pair(db, monkeypatch)
    monkeypatch.setattr(retract, "PRECLEAR_OVER", 0)
    monkeypatch.setattr(retract, "PRECLEAR_SLICE", 1)
    monkeypatch.setattr(retract, "ORPHAN_JOB_SLICE", 1)
    db.execute(
        "CREATE FUNCTION cmap.stop_here() RETURNS trigger LANGUAGE plpgsql "
        "AS $$ BEGIN RAISE EXCEPTION 'stopped'; END $$"
    )
    db.execute(
        "CREATE TRIGGER stop_here BEFORE UPDATE ON cmap.entity FOR EACH ROW "
        f"WHEN (old.id = '{ids[1]}') EXECUTE FUNCTION cmap.stop_here()"
    )
    db.commit()
    try:
        with pytest.raises(psycopg.errors.RaiseException):
            retract_or_delete_source_data(db, [gone])
        db.rollback()
        assert _texts(db) == [None, "old"]
    finally:
        db.rollback()
        db.execute("DROP FUNCTION cmap.stop_here() CASCADE")
        db.commit()
    retract_or_delete_source_data(db, [gone])
    db.commit()
    assert _texts(db) == [None, None]
    # One follow-up job per slice.
    assert _run_orphan_jobs(db) == 2


def test_the_withdrawal_clears_what_was_written_back_after_pre_clearing(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    gone, _ids = _described_pair(db, monkeypatch)
    monkeypatch.setattr(retract, "PRECLEAR_OVER", 0)
    preclear = retract.preclear_descriptions
    seen: list[list[str | None]] = []

    def then_resolve_writes(conn: Any, ids: list[str]) -> None:
        preclear(conn, ids)
        with get_pool().connection() as other:
            seen.append(
                [r[0] for r in other.execute("SELECT description FROM cmap.entity")]
            )
            other.execute(
                "UPDATE cmap.entity SET description = 'back', described_at_count = 2"
            )

    monkeypatch.setattr(retract, "preclear_descriptions", then_resolve_writes)
    retract_or_delete_source_data(db, [gone])
    db.commit()
    assert seen == [[None, None]]
    assert _texts(db) == [None, None]


def test_nothing_is_cleared_ahead_under_the_intake_lock(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    gone, _ids = _described_pair(db, monkeypatch)
    monkeypatch.setattr(retract, "PRECLEAR_OVER", 0)
    retract.lock_intake_source_changes(db)
    retract.preclear_descriptions(db, [gone])
    db.rollback()
    assert _texts(db) == ["old", "old"]


def test_narrowing_a_large_source_clears_ahead(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    gone, _ids = _described_pair(db, monkeypatch)
    monkeypatch.setattr(retract, "PRECLEAR_OVER", 0)
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'workspace' WHERE id = %s::uuid",
        (gone,),
    )
    db.commit()
    _set_visibility(db, gone, "quarantined", [], "test", False)
    db.rollback()
    assert _texts(db) == [None, None]


def test_passage_embeddings_are_cleared_in_slices(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    sid = _seed_text(db, "artwork log", "slices-1921")
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, text, locator, token_count) "
        "SELECT %s::uuid, g, 'more', '{}'::jsonb, 1 FROM generate_series(1000, 1002) g",
        (sid,),
    )
    db.execute(
        "UPDATE cmap.chunk SET embedding = %s::vector WHERE source_id = %s::uuid",
        (vector_literal(_unit("x")), sid),
    )
    db.commit()
    monkeypatch.setattr(retract, "CHUNK_SLICE", 2)
    retract_or_delete_source_data(db, [sid])
    db.commit()
    assert db.execute(
        "SELECT count(embedding), count(*) > 2 FROM cmap.chunk WHERE source_id = %s::uuid",
        (sid,),
    ).fetchone() == (0, True)


def test_shortlist_uses_binary_hnsw_without_ivfflat(db: Any) -> None:
    """_shortlist uses entity_embedding_bq_hnsw_idx and ranks closest entities."""
    near_vec = _unit("shortlist-near")
    mid_vec = _at_cosine(near_vec, 0.85, "shortlist-mid")
    far_vec = _at_cosine(near_vec, 0.25, "shortlist-far")
    near_id = _admin_entity(db, "Product", "Near Item", near_vec)
    mid_id = _admin_entity(db, "Product", "Mid Item", mid_vec)
    _admin_entity(db, "Product", "Far Item", far_vec)
    _admin_entity(db, "Process", "Wrong Type", near_vec)
    source = _seed_text(db, "Near Item.", "shortlist-bq")
    mention_id = _mention(db, source, "Product", "Near Item", near_vec)
    mention = resolve_mod.Mention(
        id=mention_id,
        entity_type="Product",
        surface_name="Near Item",
        normalized_name="near item",
        description=None,
        quote="Near Item.",
        source_title="shortlist-bq",
        has_embedding=True,
    )

    class _RecordingConn:
        def __init__(self, inner: Any) -> None:
            self._inner = inner
            self.queries: list[tuple[str, Any]] = []

        def execute(self, sql: str, params: Any = None) -> Any:
            self.queries.append((sql, params))
            return (
                self._inner.execute(sql)
                if params is None
                else self._inner.execute(sql, params)
            )

    def _has_index(node: dict[str, Any], name: str) -> bool:
        if node.get("Index Name") == name:
            return True
        return any(_has_index(child, name) for child in node.get("Plans", []))

    from brain.db import run_sql
    from brain.migrate import SQL_DIR

    run_sql(SQL_DIR / "089_entity_embedding_binary_hnsw.sql")
    db.execute("DROP INDEX IF EXISTS cmap.entity_embedding_ivfflat_idx")
    db.commit()
    try:
        # Exercise both the cmap.entity fallback and the cmap.entity_vector path.
        for use_entity_vector in (False, True):
            if use_entity_vector:
                db.execute(
                    "UPDATE cmap.entity_vector_backfill SET done_at = now()"
                )
            else:
                db.execute(
                    "UPDATE cmap.entity_vector_backfill SET done_at = NULL"
                )
            rec = _RecordingConn(db)
            rows = resolve_mod._shortlist(rec, mention, None)
            ids = [str(row[0]) for row in rows]
            assert ids[:2] == [near_id, mid_id]
            assert all(str(row[1]) != "Wrong Type" for row in rows)
            cand_query, cand_params = next(
                (q, p) for q, p in rec.queries if "binary_quantize" in q
            )
            rerank_hit = any(
                ("cmap.entity_vector" in q) == use_entity_vector
                for q, _ in rec.queries
                if "WITH near AS MATERIALIZED" in q
            )
            assert rerank_hit
            db.execute("SET LOCAL enable_seqscan = off")
            db.execute("SET LOCAL enable_sort = off")
            plan = db.execute(
                "EXPLAIN (FORMAT JSON) " + cand_query, cand_params
            ).fetchone()[0][0]["Plan"]
            assert _has_index(plan, "entity_embedding_bq_hnsw_idx")
            assert not _has_index(plan, "entity_embedding_ivfflat_idx")
            db.rollback()
    finally:
        db.rollback()


@pytest.mark.parametrize(
    ("entity_type", "surface", "short"),
    [
        ("Artifact", "1513", True),
        ("Artifact", "#475", True),
        ("Product", "13.8\"", True),
        ("Product", "40\u2019", True),
        ("Artifact", "($.42)", True),
        ("Artifact", "10/8", True),
        ("Artifact", "15133", False),
        ("Artifact", "PO 1513", False),
        ("Product", "7790 C", False),
        ("Product", "K-107", False),
        ("Product", "11x17", False),
        ("Artifact", "", False),
        ("Metric", "1513", False),
        ("Customer", "1513", False),
    ],
)
def test_what_counts_as_a_short_bare_number(
    entity_type: str, surface: str, short: bool
) -> None:
    assert waiting.is_short_number(entity_type, surface) is short


@pytest.mark.parametrize(
    ("fact", "clear"),
    [
        ("PO 1513 is listed for Avery Gifts.", True),
        ("Sales Order 7001 has PO Number 1513.", True),
        ("P.O. #1513 shipped.", True),
        ("Purchase order no. 1513 shipped.", True),
        ("The row belongs to sales order 1513.", True),
        ("Container size 1513 holds more.", True),
        ("Invoice 1513 applies to Sales Order 200.", False),
        ("Item 1513 is a frame.", False),
        ("Pull request #1513 was merged.", False),
        ("The frame is listed at store 1513.", False),
        ("P.O. Box 1513 is the address.", False),
        ("PO 15134 shipped.", False),
        ("PO 1513.5 is no order.", False),
        ("PO 1513-2 shipped.", False),
        ("PO 1513/14 shipped.", False),
        ("PO 1513 - shipped.", True),
        ("The depot 1513 is closed.", False),
        ("The subtotal is 1513.", False),
    ],
)
def test_which_facts_say_what_a_number_is(fact: str, clear: bool) -> None:
    assert waiting._says_what(fact, "1513") is clear


def _note(db: Any, mention: str, note: str) -> None:
    db.execute("UPDATE cmap.mention SET description = %s WHERE id = %s", (note, mention))
    db.commit()


def _fact(db: Any, about: str, other: str, text: str) -> str:
    """A relation from ``other`` to ``about``, so the number is the far end."""
    row = db.execute(
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, "
        "description, stance, confidence, quote) SELECT chunk_id, %s, %s, 'APPLIES_TO', "
        "%s, 'practice', 0.9, 'q' FROM cmap.mention WHERE id = %s RETURNING id::text",
        (other, about, text, about),
    ).fetchone()
    db.commit()
    return row[0]


def _by_batch(source: str) -> None:
    run_resolve()


def _by_walk(source: str) -> None:
    with resolve_mod.get_pool().connection() as conn:
        corrections = resolve_mod.load_corrections(conn)
    resolve_mod._link_known_names(corrections, resolve_mod.get_entity_vector_cache(), {})


def _by_interview(source: str) -> None:
    resolve_mod.resolve_source(source)


@pytest.mark.parametrize("link", [_by_batch, _by_walk, _by_interview])
def test_a_short_bare_number_is_linked_only_when_it_says_what_it_is(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, rare_wait: None, link: Any
) -> None:
    """#768: one entry held a price, a store number and a pull request."""
    _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    source = _seed_text(db, "a sheet with numbers", "bare-numbers")
    order = _admin_entity(db, "Artifact", "1513", _unit("1513"))
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang, source) "
        "VALUES (%s, 'Artifact', '1513', 'en', 'resolve'), "
        "(%s, 'Artifact', 'po 1513', 'en', 'resolve') ON CONFLICT DO NOTHING",
        (order, order),
    )
    buyer = _mention(db, source, "Customer", "Avery Gifts", _unit("avery"))
    price, total, invoice, column, told, worded, gone = (
        _mention(db, source, "Artifact", surface, _unit("n"))
        for surface in ("$15.13", "1513", "1513", "1513", "1513", "PO 1513", "1513")
    )
    _fact(db, price, buyer, "The PO $15.13 is not a name.")
    _fact(db, total, buyer, "The subtotal is 1513.")
    _fact(db, invoice, buyer, "Invoice 1513 is for Avery Gifts.")
    _note(db, column, "Listed under PO Number.")
    _fact(db, told, buyer, "Avery Gifts sent PO 1513.")
    withdrawn = _fact(db, gone, buyer, "Avery Gifts sent PO 1513.")
    db.execute("UPDATE cmap.relation SET retracted_at = now() WHERE id = %s", (withdrawn,))
    db.commit()

    link(source)

    assert {_entity_of(db, m) for m in (column, told, worded)} == {order}
    assert {_entity_of(db, m) for m in (price, total, invoice, gone)} == {"None"}
    assert db.execute(
        "SELECT count(*) FROM cmap.mention WHERE waits_since IS NOT NULL"
    ).fetchone() == (4,)
    db.commit()


def test_a_waiting_number_is_linked_once_a_fact_says_what_it_is(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, rare_wait: None
) -> None:
    _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    source = _seed_text(db, "a sheet with numbers", "late-fact")
    buyer = _mention(db, source, "Customer", "Avery Gifts", _unit("avery"))
    known, late, other = (
        _mention(db, source, "Artifact", "1513", _unit("n")) for _ in range(3)
    )
    _note(db, known, "Listed under PO Number.")
    assert run_resolve()["numbers_aside"] == 2
    assert not _due(db)
    db.commit()

    _fact(db, late, buyer, "PO 1513 is for Avery Gifts.")
    assert run_resolve()["names_waiting"] == 1
    assert _entity_of(db, late) == _entity_of(db, known) != "None"
    assert _entity_of(db, other) == "None"


def test_a_new_number_is_linked_once_a_later_fact_says_what_it_is(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, rare_wait: None
) -> None:
    """No entry has this number yet, so its name alone never releases it."""
    _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    source = _seed_text(db, "a sheet with numbers", "new-number")
    buyer = _mention(db, source, "Customer", "Avery Gifts", _unit("avery"))
    told, other = (_mention(db, source, "Artifact", "1513", _unit("n")) for _ in range(2))
    run_resolve()
    assert _entity_of(db, told) == _entity_of(db, other) == "None"
    db.commit()

    _fact(db, told, buyer, "PO 1513 is for Avery Gifts.")
    _fact(db, other, buyer, "The subtotal is 1513.")
    run_resolve()
    assert _entity_of(db, told) != "None"
    assert _entity_of(db, other) == "None"


def test_a_number_a_person_decided_about_is_linked(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env, rare_wait: None
) -> None:
    """A correction always wins over what the map works out by itself."""
    _fake(monkeypatch)
    fake_embeddings(monkeypatch)
    source = _seed_text(db, "a sheet with numbers", "decided")
    order = _admin_entity(db, "Artifact", "PO 1513", _unit("po"))
    record_correction(
        db, target_kind="entity", target_key="1513|Artifact", action="merge",
        payload={"pair": "po 1513|Artifact"},
    )
    db.commit()
    mention = _mention(db, source, "Artifact", "1513", _unit("n"))
    run_resolve()
    assert _entity_of(db, mention) == order


def test_a_customer_number_keeps_a_name_from_the_entry_of_another(
    monkeypatch: pytest.MonkeyPatch, db: Any, frontier_env
) -> None:
    """Even when the model takes Walmart.com for the Wal-Mart stores (#3071)."""
    _fake(monkeypatch, same={"WAL060 WAL-MART": "WAL-MART STORES"})
    fake_embeddings(monkeypatch)
    stores = _admin_entity(db, "Customer", "WAL-MART STORES INC")
    online = _admin_entity(db, "Customer", "WAL-MART.COM")
    _alias(db, stores, "Customer", "wal010")
    _alias(db, online, "Customer", "wal060")
    name = "WAL060 WAL-MART"
    mail = _mail(db, name, "customer-number")
    mention = _mention(db, mail, "Customer", name, None)
    blocked = resolve_mod._blocker(
        db, resolve_mod.load_corrections(db), "wal060 walmart|Customer"
    )
    assert blocked(stores) and not blocked(online)
    run_resolve()
    assert _entity_of(db, mention) not in {"None", stores}
