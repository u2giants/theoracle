"""Shared setup for the apps/brain test suite.

Tests run against a real Postgres (the CI service or the local dev database):
the migrations are applied once per session, two stand-in employee tables
back the plan §8 admin lookup, and storage is faked so intake never talks to
Supabase.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from brain import storage as storage_mod
from brain.config import get_settings
from brain.seats import clear_cache as clear_seat_cache

TEST_TOKEN = "brain-test-token"
ADMIN_AUTH_USER_ID = "00000000-0000-4000-8000-0000000000a2"
EMPLOYEE_AUTH_USER_ID = "00000000-0000-4000-8000-0000000000b2"

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
RECORDED_DIR = FIXTURES_DIR / "recorded"

_EMPLOYEE_STUBS_SQL = """
CREATE TABLE IF NOT EXISTS public.employees (
  id uuid PRIMARY KEY,
  email text UNIQUE,
  name text,
  role text,
  is_admin boolean NOT NULL DEFAULT false,
  disabled_at timestamp,
  locale text,
  created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE public.employees ADD COLUMN IF NOT EXISTS locale text;
ALTER TABLE public.employees ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE public.employees ADD COLUMN IF NOT EXISTS department text;
ALTER TABLE public.employees ADD COLUMN IF NOT EXISTS departments text[] DEFAULT '{}';
CREATE TABLE IF NOT EXISTS public.employee_identities (
  id uuid PRIMARY KEY,
  employee_id uuid NOT NULL,
  auth_user_id uuid NOT NULL UNIQUE,
  email text
);
ALTER TABLE public.employee_identities ADD COLUMN IF NOT EXISTS email text;
CREATE TABLE IF NOT EXISTS public.employee_directory_roles (
  employee_id uuid NOT NULL,
  role_name text NOT NULL,
  PRIMARY KEY (employee_id, role_name)
);
INSERT INTO public.employees (id, email, name, role, is_admin) VALUES
  ('00000000-0000-4000-8000-0000000000a1', 'admin@test.invalid', 'Test Admin', 'Operations', true),
  ('00000000-0000-4000-8000-0000000000b1', 'employee@test.invalid', 'Test Employee', 'Design', false)
ON CONFLICT (id) DO NOTHING;
INSERT INTO public.employee_identities (id, employee_id, auth_user_id) VALUES
  ('00000000-0000-4000-8000-0000000000a3', '00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000000a2'),
  ('00000000-0000-4000-8000-0000000000b3', '00000000-0000-4000-8000-0000000000b1', '00000000-0000-4000-8000-0000000000b2')
ON CONFLICT (id) DO NOTHING;
"""


def files_in_share(counts: dict[str, int], index: int, total: int) -> set[str]:
    """Deal test files into ``total`` shares of about as many tests each."""
    if not 0 <= index < total:
        raise ValueError(f"no share {index} of {total}")
    shares: list[set[str]] = [set() for _ in range(total)]
    sizes = [0] * total
    for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        smallest = sizes.index(min(sizes))
        shares[smallest].add(name)
        sizes[smallest] += count
    return shares[index]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep only this CI job's share (BRAIN_TEST_SHARE, e.g. "0/3") of the tests."""
    share = os.environ.get("BRAIN_TEST_SHARE")
    if not share:
        return
    index, total = map(int, share.split("/"))
    files = [item.path.name for item in items]
    mine = files_in_share(Counter(files), index, total)
    config.hook.pytest_deselected(
        items=[item for item, name in zip(items, files, strict=True) if name not in mine]
    )
    items[:] = [item for item, name in zip(items, files, strict=True) if name in mine]


class FakeStorage:
    """In-memory stand-in for Supabase Storage."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def upload(self, key: str, data: bytes, content_type: str) -> None:
        del content_type
        self.objects[key] = data

    def download(self, key: str) -> bytes:
        if key not in self.objects:
            raise storage_mod.StorageError(f"no such key: {key}", 404)
        return self.objects[key]

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    def list(self, prefix: str = "") -> list[str]:
        return sorted(key for key in self.objects if key.startswith(prefix))


@pytest.fixture(scope="session", autouse=True)
def _brain_env(request: pytest.FixtureRequest) -> None:
    """Set the shared token, apply migrations and install employee stubs."""
    # Guard the shared migrations and cleanup before any ops fixture can run.
    if any("ops_dsn" in item.fixturenames or item.path.name == "test_ops_isolation.py"
           for item in request.session.items):
        dsn = os.getenv("BRAIN_TEST_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
        if not dsn and os.getenv("GITHUB_ACTIONS") == "true":
            # brain-ci supplies only DATABASE_URL for its local disposable service.
            ci_url = os.getenv("DATABASE_URL", "")
            params = psycopg.conninfo.conninfo_to_dict(ci_url)
            if (params.get("host") == "localhost" and params.get("dbname") == "brain_test"
                    and not params.keys() - {"host", "port", "dbname", "user", "password"}):
                dsn = ci_url
        if not dsn or not dsn.strip():
            pytest.fail("Set BRAIN_TEST_DATABASE_URL or TEST_DATABASE_URL to a disposable database")
        os.environ["DATABASE_URL"] = os.environ["BRAIN_TEST_DATABASE_URL"] = dsn
    os.environ["BRAIN_SHARED_TOKEN"] = TEST_TOKEN
    # Exercise retained legacy readers and jobs. The Off and freeze tests
    # explicitly select their production settings.
    os.environ.setdefault("BRAIN_ANSWER_MAP_MODE", "full")
    os.environ.setdefault("BRAIN_LEGACY_GRAPHRAG_FROZEN", "false")
    for var in ("SHARED_AI_DATABASE_URL", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"):
        os.environ.pop(var, None)
    get_settings.cache_clear()
    from brain.migrate import migrate

    migrate()
    settings = get_settings()
    with psycopg.connect(settings.database_url, connect_timeout=5) as conn:
        conn.execute(_EMPLOYEE_STUBS_SQL)
        conn.commit()


@pytest.fixture(autouse=True)
def _clean_cmap() -> None:
    """Empty the intake tables so every test starts from zero sources."""
    from brain import versions
    from brain.answer.answer import flush_traces

    flush_traces()
    versions._recomputed_at = None
    from brain import llm as _llm

    _llm._credit_out_until.clear()
    _llm._credit_probing.clear()
    _llm._credit_out_model.clear()
    get_settings.cache_clear()
    settings = get_settings()
    with psycopg.connect(settings.database_url, connect_timeout=5) as conn:
        conn.execute(
            "TRUNCATE cmap.answer_trace, cmap.source, cmap.job, cmap.entity, cmap.community, "
            "cmap.graph_version, cmap.eval_question, cmap.eval_run, cmap.model_seat, "
            "cmap.teams_intake, cmap.review_flag, cmap.correction, cmap.function, "
            "cmap.insight, cmap.sample_delay, cmap.gap, cmap.function_coverage, cmap.conversation, "
            "cmap.process_flow, cmap.contradiction, cmap.employee_flags, "
            "cmap.standing_rule, cmap.standing_rule_text, "
            "cmap.correction_note, cmap.interview_conversation, cmap.colab_lease, "
            "cmap.authority_rule, cmap.company_constitution, cmap.business_term, "
            "cmap.clickup_task_event, cmap.clickup_webhook, cmap.clickup_process_capture, "
            "cmap.clickup_content_item, cmap.source_parent_link, "
            "cmap.openai_batch_item, cmap.flex_result_cache, cmap.model_route_guard, "
            "cmap.email_conversation_alias, cmap.community_clustering, "
            "cmap.entity_recount, cmap.entity_repair, cmap.ai_cost_daily, "
            "cmap.google_free_day, cmap.rollup_change, cmap.intake_roster CASCADE"
        )
        conn.execute(
            "INSERT INTO cmap.worker_setting (id, draining, reason, updated_by, private_talk_since) "
            "VALUES (true, false, NULL, NULL, 'infinity') "
            "ON CONFLICT (id) DO UPDATE SET draining = false, reason = NULL, "
            "updated_by = NULL, updated_at = now(), known_names_after = NULL, "
            "private_talk_since = 'infinity'"  # test_private_talk.py moves it
        )
        conn.commit()
    clear_seat_cache()
    from brain.route_guard import clear_cache as clear_route_guard_cache

    clear_route_guard_cache()
    from brain.constitution import clear_cache as _clear_constitution_cache

    _clear_constitution_cache()
    from brain.mail_privacy import clear_withheld_cache

    clear_withheld_cache()


@pytest.fixture()
def db() -> Iterator[psycopg.Connection]:
    """Yield a psycopg connection to the test database."""
    conn = psycopg.connect(get_settings().database_url, connect_timeout=5)
    yield conn
    conn.close()


def approve_all_questions(db: Any) -> None:
    """Approve every seeded eval question so the eval runner will score them
    (plan B1: only approved questions count toward the eval bar)."""
    db.execute("UPDATE cmap.eval_question SET approved_at = now()")
    db.commit()


def reseed() -> None:
    """Put the 13 starting departments back after the per-test clean-up."""
    from brain.db import run_sql
    from brain.migrate import SQL_DIR

    run_sql(SQL_DIR / "022_functions.sql")


@pytest.fixture()
def storage(monkeypatch: pytest.MonkeyPatch) -> FakeStorage:
    """Swap Supabase Storage for an in-memory fake."""
    fake = FakeStorage()
    monkeypatch.setattr(storage_mod, "get_storage", lambda settings=None: fake)
    return fake


@pytest.fixture()
def client(storage: FakeStorage) -> TestClient:
    """Return a test client wired to the fake storage."""
    from brain.main import app

    return TestClient(app)


@pytest.fixture()
def admin_headers() -> dict[str, str]:
    """Headers for the admin test employee."""
    return {"x-brain-token": TEST_TOKEN, "x-user-id": ADMIN_AUTH_USER_ID}


@pytest.fixture()
def user_headers() -> dict[str, str]:
    """Headers for the non-admin test employee."""
    return {"x-brain-token": TEST_TOKEN, "x-user-id": EMPLOYEE_AUTH_USER_ID}


def load_recorded(name: str) -> dict[str, Any]:
    """Load one recorded model response from ``tests/fixtures/recorded/``."""
    return json.loads((RECORDED_DIR / name).read_text(encoding="utf-8"))


def fake_vision(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> list[list[dict[str, Any]]]:
    """Replay a recorded vision response; return the message log of the calls."""
    from brain.read import vision

    recorded = load_recorded(name)
    calls: list[list[dict[str, Any]]] = []

    def _post_chat(
        messages: list[dict[str, Any]],
        settings: Any,
    ) -> dict[str, Any]:
        del settings
        calls.append(messages)
        return {
            "choices": [{"message": {"content": json.dumps(recorded)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        }

    monkeypatch.setattr(vision, "_post_chat", _post_chat)
    return calls


def fake_embeddings(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Replace the embeddings transport; return the batch log of the calls."""
    from brain import embed as embed_mod

    calls: list[list[str]] = []

    def _post_embeddings(
        texts: list[str],
        settings: Any,
    ) -> tuple[list[list[float]], dict[str, int]]:
        calls.append(list(texts))
        vectors = [[0.001 * len(text)] * settings.brain_embed_dims for text in texts]
        return vectors, {"embedding_tokens": len(texts) * 3}

    monkeypatch.setattr(embed_mod, "_post_embeddings", _post_embeddings)
    return calls


class FakeScaleDown:
    """Replay recorded ScaleDown ``/classify`` and ``/extract`` responses.

    Each recorded entry matches on a substring of the chunk text; a chunk that
    matches nothing gets the recorded default (chatter, no entities), which is
    how most of a transcript looks.
    """

    def __init__(self, names: list[str]) -> None:
        self.classify_calls: list[str] = []
        self.extract_calls: list[str] = []
        self.classify_entries: list[dict[str, Any]] = []
        self.extract_entries: list[dict[str, Any]] = []
        self.defaults: dict[str, dict[str, Any]] = {}
        for name in names:
            recorded = json.loads(
                (RECORDED_DIR / "scaledown" / name).read_text(encoding="utf-8")
            )
            self.classify_entries.extend(recorded.get("classify") or [])
            self.extract_entries.extend(recorded.get("extract") or [])
            self.defaults.update(recorded.get("defaults") or {})

    def _pick(self, stage: str, text: str) -> dict[str, Any]:
        entries = self.classify_entries
        if stage != "classify":
            entries = self.extract_entries
        for entry in entries:
            match = str(entry.get("match") or "")
            if match and match in text:
                return dict(entry["response"])
        return dict(self.defaults[stage])

    def __call__(
        self, path: str, body: dict[str, Any], settings: Any
    ) -> dict[str, Any]:
        del settings
        text = str(body.get("text") or "")
        if path == "/classify":
            self.classify_calls.append(text)
            return self._pick("classify", text)
        self.extract_calls.append(text)
        return self._pick("extract", text)


def fake_scaledown(monkeypatch: pytest.MonkeyPatch, *names: str) -> FakeScaleDown:
    """Replay recorded flat fixtures through the Decisions + flat-chat HTTP seams."""
    from brain.extract import flat

    fake = FakeScaleDown(list(names))
    monkeypatch.setenv("BRAIN_DECISION_MODEL", "liquid/d1.3-ultra")
    if not os.environ.get("OPENROUTER_API_KEY"):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter-key")
    if not os.environ.get("BRAIN_FLAT_MODEL") and not os.environ.get(
        "BRAIN_FRONTIER_MODEL"
    ):
        monkeypatch.setenv("BRAIN_FLAT_MODEL", "test/flat")
    get_settings.cache_clear()

    def _fake_decision(
        state: str,
        questions: dict[str, Any],
        **_kw: Any,
    ) -> dict[str, Any]:
        del questions
        fake.classify_calls.append(state)
        picked = fake._pick("classify", state)
        return {
            "answers": {
                "passage_kind": {
                    "choice": picked.get("top_label"),
                    "probabilities": picked.get("scores") or {},
                }
            }
        }

    def _fake_post_chat(
        messages: list[dict[str, Any]],
        settings: Any,
    ) -> dict[str, Any]:
        del settings
        raw_content = str((messages[-1] if messages else {}).get("content") or "")
        marker = "<<<\n"
        start = raw_content.find(marker)
        end = raw_content.rfind("\n>>>")
        chunk_text = (
            raw_content[start + len(marker) : end]
            if start >= 0 and end > start
            else raw_content
        )
        fake.extract_calls.append(chunk_text)
        picked = fake._pick("extract", chunk_text)
        body = {
            "top_label": "process",
            "scores": {"process": 0.9},
            "entities": picked.get("entities") or [],
        }
        return {
            "choices": [{"message": {"content": json.dumps(body)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        }

    monkeypatch.setattr(flat, "post_decision", _fake_decision)
    monkeypatch.setattr(flat, "_post_chat", _fake_post_chat)
    return fake


def fake_frontier(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> list[list[dict[str, Any]]]:
    """Replay one recorded frontier flat response; return the message log."""
    from brain.extract import flat

    recorded = json.loads(
        (RECORDED_DIR / "scaledown" / name).read_text(encoding="utf-8")
    )
    calls: list[list[dict[str, Any]]] = []

    def _post_chat(
        messages: list[dict[str, Any]],
        settings: Any,
    ) -> dict[str, Any]:
        del settings
        calls.append(messages)
        return {
            "choices": [{"message": {"content": json.dumps(recorded)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        }

    monkeypatch.setattr(flat, "_post_chat", _post_chat)
    return calls


class FakeRelations:
    """Replay recorded frontier relations responses, matched on chunk text."""

    def __init__(self, name: str) -> None:
        recorded = json.loads(
            (RECORDED_DIR / "frontier" / name).read_text(encoding="utf-8")
        )
        self.entries: list[dict[str, Any]] = recorded.get("responses") or []
        self.default: dict[str, Any] = recorded.get("default") or {"relations": []}
        self.prompts: list[str] = []
        self.override: dict[str, Any] | None = None

    def _passage(self, prompt: str) -> str:
        return prompt.split("PASSAGE:\n<<<\n", 1)[-1].split("\n>>>", 1)[0]

    def __call__(self, messages: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
        del settings
        prompt = str(messages[-1]["content"])
        self.prompts.append(prompt)
        passage = self._passage(prompt)
        response = self.override if self.override is not None else self.default
        if self.override is None:
            for entry in self.entries:
                if str(entry.get("match") or "") in passage:
                    response = entry["response"]
                    break
        return {
            "choices": [{"message": {"content": json.dumps(response)}}],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "total_tokens": 120,
            },
        }


def fake_relations(
    monkeypatch: pytest.MonkeyPatch, name: str = "relations.json"
) -> FakeRelations:
    """Replay recorded frontier responses through the relations HTTP seam."""
    from brain.extract import relations

    fake = FakeRelations(name)
    monkeypatch.setattr(relations, "_post_chat", fake)
    return fake


@pytest.fixture(autouse=True)
def _no_retention_list(monkeypatch):
    """Tests must not read OpenRouter's public list of no-retention hosts."""
    import time  # noqa: PLC0415

    from brain import provider_registry  # noqa: PLC0415

    monkeypatch.setattr(provider_registry, "_ZDR_CACHE", (time.monotonic(), frozenset()))


@pytest.fixture(autouse=True)
def _no_cost_thread(monkeypatch):
    """Tests save AI cost totals themselves, never from a background thread."""
    from brain import ai_cost  # noqa: PLC0415

    ai_cost._totals.clear()
    monkeypatch.setattr(ai_cost, "_start_flusher", lambda: None)


@pytest.fixture(autouse=True)
def _no_embed_backoff(monkeypatch):
    """Embedding retries wait in production; tests must not."""
    import brain.embed as _embed  # noqa: PLC0415

    monkeypatch.setattr(_embed, "EMBED_BACKOFF_SECONDS", 0.0)
