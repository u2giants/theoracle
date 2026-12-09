"""Throughput, exactness, 429 resilience, and lock-handover tests for resolve (#768)."""

from __future__ import annotations

import json
import math
import random
import threading
from typing import Any

import httpx
import numpy as np
import pytest

from brain import embed as embed_mod
from brain import llm
from brain.config import Settings, get_settings
from brain.db import lock_entity_writes
from brain.embed import vector_literal
from brain.resolve import resolve as resolve_mod
from brain.resolve.index import LexicalTypeIndex


def _unit(seed: str, dims: int = 1024) -> list[float]:
    rng = random.Random(seed)
    vec = [rng.gauss(0.0, 1.0) for _ in range(dims)]
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec]


def test_lexical_index_matches_brute_force_names_related() -> None:
    """LexicalTypeIndex must have 100% recall vs brute-force ``names_related``."""
    corpus = [
        "DesignFlow",
        "DFlow",
        "ClickUp",
        "Click Up",
        "Licensing Manager",
        "Lic Manager",
        "Liz Parkin",
        "Liz",
        "PO",
        "P.O.",
        "采购流程",
        "採購流程",
        "Artwork Approval Sheet",
        "Art Approval Sheet",
        "aaaaaa",
        "aaaaaab",
        "Production Checklist",
        "Product Checklist",
        "AB",
        "X",
    ]
    rng = random.Random(42)
    alphabet = "abcdefghijklmno"
    for i in range(180):
        word = "".join(rng.choice(alphabet) for _ in range(rng.randint(3, 12)))
        if i % 3 == 0:
            word = word + " " + "".join(rng.choice(alphabet) for _ in range(rng.randint(2, 7)))
        corpus.append(word)
        if len(word) >= 6:
            # Add near-typos at edit distance 1-2 to stress SequenceMatcher >= 0.8.
            chars = list(word)
            pos = rng.randrange(len(chars))
            chars[pos] = rng.choice(alphabet)
            corpus.append("".join(chars))
            if i % 2 == 0:
                corpus.append(word[:pos] + word[pos + 1 :])

    lex = LexicalTypeIndex()
    entities: list[tuple[str, str]] = []
    for idx, name in enumerate(corpus):
        eid = f"e-{idx}"
        entities.append((eid, name))
        lex.add(eid, name.casefold())

    queries = corpus[:40] + ["dflow", "clickup", "lic manager", "po", "aaaaaa", "採購流程"]
    for q in queries:
        qnorm = q.casefold()
        expected = []
        seen = set()
        for eid, name in entities:
            if eid not in seen and resolve_mod.names_related(qnorm, name.casefold()):
                seen.add(eid)
                expected.append(eid)
        got = lex.candidates(qnorm, resolve_mod.names_related)
        assert set(got) == set(expected), f"Mismatch for query {q!r}"


def test_wave_conflict_detection_separates_related_mentions() -> None:
    def make_m(idx: int, etype: str, surf: str) -> resolve_mod.Mention:
        return resolve_mod.Mention(
            id=f"m-{idx}",
            entity_type=etype,
            surface_name=surf,
            normalized_name=surf.casefold(),
            description=None,
            quote=surf,
            source_title="t",
            has_embedding=True,
        )

    v_a = np.asarray([1.0, 0.0, 0.0], dtype=np.float32)
    v_b = np.asarray([0.0, 1.0, 0.0], dtype=np.float32)
    v_close = np.asarray([0.8, 0.6, 0.0], dtype=np.float32)

    wave = [(make_m(1, "System", "DesignFlow"), v_a)]
    # Abbreviation conflict
    assert resolve_mod._conflicts_with_wave(make_m(2, "System", "DFlow"), v_b, wave)
    # Compact conflict
    assert resolve_mod._conflicts_with_wave(make_m(3, "System", "Design Flow"), v_b, wave)
    # Cosine >= 0.60 conflict
    assert resolve_mod._conflicts_with_wave(make_m(4, "System", "Unrelated"), v_close, wave)
    # Unrelated and orthogonal
    assert not resolve_mod._conflicts_with_wave(make_m(5, "System", "NetSuite"), v_b, wave)

    p_wave = [(make_m(6, "Person", "Jessica Smith"), v_a)]
    assert resolve_mod._conflicts_with_wave(make_m(7, "Person", "Jessica"), v_b, p_wave)
    assert resolve_mod._conflicts_with_wave(make_m(8, "Person", "J. S."), v_b, p_wave)


def test_embed_texts_parallel_and_429_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    delays: list[float] = []
    calls = {"n": 0}

    def fake_req(payload: dict[str, Any], settings: Any) -> httpx.Response:
        del settings
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, text="limit", headers={"Retry-After": "2.5"})
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": i, "embedding": [float(len(t)), 1.0]}
                    for i, t in enumerate(payload["input"])
                ],
                "usage": {"total_tokens": len(payload["input"])},
            },
        )

    monkeypatch.setattr(embed_mod, "_embeddings_request", fake_req)
    monkeypatch.setattr(embed_mod, "stage_model", lambda *_a: "test/embed")
    monkeypatch.setattr(embed_mod, "apply_to_payload", lambda p, _s: p)
    monkeypatch.setattr(embed_mod, "log_openrouter_call", lambda **_kw: None)
    monkeypatch.setattr(embed_mod.time, "sleep", delays.append)

    s = Settings(openrouter_api_key="ok", brain_embed_dims=2)
    texts = [f"name-{i}" for i in range(130)]
    usage: dict[str, int] = {}
    vecs = embed_mod.embed_texts(texts, settings=s, usage=usage, max_workers=4)
    assert len(vecs) == 130
    assert vecs[0] == [float(len("name-0")), 1.0]
    assert vecs[-1] == [float(len("name-129")), 1.0]
    assert delays == [2.5]
    assert usage["embedding_batches"] == 3


def test_parallel_waves_unlock_during_judge_and_preserve_flex(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Integration test: parallel waves batch embeddings, release entity lock
    during judge HTTP calls, and preserve ``background_pricing()`` in threads."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "openai/gpt-6-luna")
    monkeypatch.setenv("BRAIN_OPENAI_API_KEY", "test-oa-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")
    get_settings.cache_clear()

    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('text', 'wave test', 'cmap/wave/test.txt', 'sha-wave', 10) "
        "RETURNING id::text"
    ).fetchone()[0]
    chunk_id = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, 'wave text', 5) RETURNING id::text",
        (source_id,),
    ).fetchone()[0]

    # Seed 55 existing entities so max_wave = cfg.brain_resolve_wave_size (>1),
    # then 6 unrelated unresolved mentions (with distinct names & orthogonal stored
    # vectors) that each match one Target System via name-only cosine ~0.75.
    pinned: dict[str, list[float]] = {}
    for i in range(55):
        v = _unit(f"cluster-{i % 6}") if i < 6 else _unit(f"bg-{i}")
        eid = db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name, description, embedding) "
            "VALUES ('System', %s, 'existing', %s::vector) RETURNING id::text",
            (f"Target System {i:02d}", vector_literal(v)),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang, source) "
            "VALUES (%s, 'System', %s, 'en', 'resolve')",
            (eid, f"target system {i:02d}"),
        )
        pinned[f"Target System {i:02d}"] = _unit(f"name-target-{i}")

    tool_names = (
        "SapphireERP",
        "CobaltWMS",
        "EmeraldCRM",
        "QuartzPLM",
        "ObsidianHR",
        "TopazBI",
    )
    for i, surf in enumerate(tool_names):
        t_name_vec = pinned[f"Target System {i:02d}"]
        o_vec = _unit(f"ortho-{i}")
        dot = sum(a * b for a, b in zip(t_name_vec, o_vec, strict=True))
        ortho = [o - dot * b for o, b in zip(o_vec, t_name_vec, strict=True)]
        onorm = math.sqrt(sum(x * x for x in ortho))
        pinned[surf] = [
            0.75 * b + math.sqrt(1 - 0.75**2) * o / onorm
            for b, o in zip(t_name_vec, ortho, strict=True)
        ]
        m_vec = _unit(f"cluster-{i}")
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, embedding) "
            "VALUES (%s, 'System', %s, %s, %s, %s::vector)",
            (chunk_id, surf, surf.casefold(), f"We use {surf} daily.", vector_literal(m_vec)),
        )
    # Add 2 duplicates that should piggyback on the leader.
    for _ in range(2):
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, embedding) "
            "VALUES (%s, 'System', %s, %s, %s, %s::vector)",
            (
                chunk_id,
                tool_names[0],
                tool_names[0].casefold(),
                f"We use {tool_names[0]} daily.",
                vector_literal(_unit("cluster-0")),
            ),
        )
    db.commit()

    embed_calls: list[list[str]] = []

    def fake_embed_names(
        names: list[str], settings: Any, usage: dict[str, int]
    ) -> list[list[float]]:
        del settings, usage
        embed_calls.append(list(names))
        return [pinned.get(n, _unit(f"fallback:{n}")) for n in names]

    monkeypatch.setattr(resolve_mod, "embed_names", fake_embed_names)
    monkeypatch.setattr(
        embed_mod,
        "_post_embeddings",
        lambda texts, settings: ([[0.01] * settings.brain_embed_dims for _ in texts], {}),
    )

    seen_bg: list[bool] = []
    lock_acquired_during_judge = {"ok": False}
    barrier = threading.Barrier(6, timeout=5)
    judge_lock = threading.Lock()
    checked_lock = {"done": False}

    def fake_post_chat(
        messages: list[dict[str, Any]], settings: Any, max_tokens: int = 4000
    ) -> dict[str, Any]:
        del settings, max_tokens
        prompt = str(messages[-1]["content"])
        if "CANDIDATES:" not in prompt:
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"canonical_name": "SapphireERP", "description": "Desc."}
                            )
                        }
                    }
                ],
                "usage": {"total_tokens": 10},
            }
        seen_bg.append(llm.is_background())
        barrier.wait()
        with judge_lock:
            if not checked_lock["done"]:
                checked_lock["done"] = True
                # Verify ENTITY_WRITE_LOCK is free while judge calls are in flight!
                with _direct_conn() as other:
                    lock_entity_writes(other)
                    other.rollback()
                    lock_acquired_during_judge["ok"] = True
        return {
            "choices": [
                {"message": {"content": json.dumps({"same_as": None, "confidence": 0.0, "reason": "diff"})}}
            ],
            "usage": {"total_tokens": 10},
        }

    def _direct_conn():
        import psycopg

        return psycopg.connect(get_settings().database_url, connect_timeout=5)

    monkeypatch.setattr(resolve_mod, "_post_chat", fake_post_chat)

    with llm.background_pricing():
        stats = resolve_mod.run_resolve()

    assert len(embed_calls) <= 2  # Leader names + candidate names embedded in <=2 batches!
    assert seen_bg == [True] * 6
    assert lock_acquired_during_judge["ok"] is True
    assert stats["new"] == 6
    assert stats["alias"] == 2
    assert db.execute("SELECT count(*) FROM cmap.mention WHERE entity_id IS NULL").fetchone()[0] == 0
    get_settings.cache_clear()


def test_describe_uses_geometric_threshold(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Entities are described at 3 mentions, skipped at 4-5, and refreshed at 6."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")
    get_settings.cache_clear()

    describe_calls: list[str] = []

    def fake_post(messages: list[dict[str, Any]], settings: Any, max_tokens: int = 4000) -> dict[str, Any]:
        del settings, max_tokens
        describe_calls.append(str(messages[-1]["content"]))
        return {
            "choices": [{"message": {"content": json.dumps({"canonical_name": "Acme", "description": "Desc."})}}],
            "usage": {"total_tokens": 10},
        }

    monkeypatch.setattr(resolve_mod, "_post_chat", fake_post)
    monkeypatch.setattr(
        embed_mod,
        "_post_embeddings",
        lambda texts, settings: ([[0.01] * settings.brain_embed_dims for _ in texts], {}),
    )
    monkeypatch.setattr(
        resolve_mod,
        "embed_names",
        lambda names, settings, usage: [_unit(n) for n in names],
    )

    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('text', 'geo', 'cmap/geo/a.txt', 'sha-geo', 10) RETURNING id::text"
    ).fetchone()[0]
    chunk_id = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, 'Acme', 1) RETURNING id::text",
        (source_id,),
    ).fetchone()[0]
    eid = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, mention_count) "
        "VALUES ('System', 'Acme', 3) RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, entity_id) "
        "VALUES (%s, 'System', 'Acme', 'acme', 'Acme works.', %s)",
        (chunk_id, eid),
    )
    db.commit()

    resolve_mod.run_resolve()
    assert len(describe_calls) == 1

    for mc in (4, 5):
        db.execute("UPDATE cmap.entity SET mention_count = %s WHERE id = %s", (mc, eid))
        db.commit()
        resolve_mod.run_resolve()
        assert len(describe_calls) == 1

    db.execute("UPDATE cmap.entity SET mention_count = 6 WHERE id = %s", (eid,))
    db.commit()
    resolve_mod.run_resolve()
    assert len(describe_calls) == 2
    get_settings.cache_clear()


def test_phase2_exact_uses_lateral_only_for_alias_misses(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Rule 2 exact SQL runs ``CROSS JOIN LATERAL`` only for alias misses (#768)."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")
    get_settings.cache_clear()

    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('text', 'phase2', 'cmap/phase2/a.txt', 'sha-phase2', 10) "
        "RETURNING id::text"
    ).fetchone()[0]
    chunk_id = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, 'phase2 text', 5) RETURNING id::text",
        (source_id,),
    ).fetchone()[0]

    # Entity A: linked mention WITHOUT an entity_alias row -> Rule 2 exact match.
    exact_eid = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description) "
        "VALUES ('System', 'LegacyTool', 'existing') RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, entity_id) "
        "VALUES (%s, 'System', 'LegacyTool', 'legacytool', 'LegacyTool runs.', %s)",
        (chunk_id, exact_eid),
    )

    # Entity B: WITH an entity_alias row -> Rule 1 alias match (skipped from Phase 2 SQL).
    alias_eid = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description) "
        "VALUES ('System', 'KnownTool', 'existing') RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang, source) "
        "VALUES (%s, 'System', 'knowntool', 'en', 'resolve')",
        (alias_eid,),
    )

    # Unresolved mentions for both.
    m_exact = db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote) "
        "VALUES (%s, 'System', 'LegacyTool', 'legacytool', 'LegacyTool again.') RETURNING id::text",
        (chunk_id,),
    ).fetchone()[0]
    m_alias = db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote) "
        "VALUES (%s, 'System', 'KnownTool', 'knowntool', 'KnownTool again.') RETURNING id::text",
        (chunk_id,),
    ).fetchone()[0]
    db.commit()

    monkeypatch.setattr(
        embed_mod,
        "_post_embeddings",
        lambda texts, settings: ([[0.01] * settings.brain_embed_dims for _ in texts], {}),
    )
    monkeypatch.setattr(
        resolve_mod,
        "embed_names",
        lambda names, settings, usage: [_unit(n) for n in names],
    )

    stats = resolve_mod.run_resolve()
    assert stats.get("exact", 0) >= 1
    assert stats.get("alias", 0) >= 1
    got_exact = db.execute(
        "SELECT entity_id::text FROM cmap.mention WHERE id = %s", (m_exact,)
    ).fetchone()[0]
    got_alias = db.execute(
        "SELECT entity_id::text FROM cmap.mention WHERE id = %s", (m_alias,)
    ).fetchone()[0]
    assert got_exact == exact_eid
    assert got_alias == alias_eid
    get_settings.cache_clear()


def test_cross_type_packing_and_name_only_wave_conflicts(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Identical context embeddings but orthogonal names pack into one cross-type wave."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "openai/gpt-6-luna")
    monkeypatch.setenv("BRAIN_OPENAI_API_KEY", "test-oa-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")
    get_settings.cache_clear()

    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('text', 'xtype', 'cmap/xtype/a.txt', 'sha-xtype', 10) "
        "RETURNING id::text"
    ).fetchone()[0]
    chunk_id = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, 'xtype text', 5) RETURNING id::text",
        (source_id,),
    ).fetchone()[0]

    pinned: dict[str, list[float]] = {}
    shared_prod_ctx = _unit("shared-prod-ctx")
    shared_art_ctx = _unit("shared-art-ctx")
    for etype, shared_ctx in (("Product", shared_prod_ctx), ("Artifact", shared_art_ctx)):
        for i in range(55):
            v = shared_ctx if i == 0 else _unit(f"{etype}-bg-{i}")
            cname = f"Existing {etype} {i:02d}"
            eid = db.execute(
                "INSERT INTO cmap.entity (entity_type, canonical_name, description, embedding) "
                "VALUES (%s, %s, 'existing', %s::vector) RETURNING id::text",
                (etype, cname, vector_literal(v)),
            ).fetchone()[0]
            db.execute(
                "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang, source) "
                "VALUES (%s, %s, %s, 'en', 'resolve')",
                (eid, etype, cname.casefold()),
            )
            pinned[cname] = _unit(f"name-{etype}-{i}")

    def near_cosine(base: list[float], cos: float, seed: str) -> list[float]:
        o = _unit(seed)
        dot = sum(a * b for a, b in zip(base, o, strict=True))
        ortho = [x - dot * b for x, b in zip(o, base, strict=True)]
        onorm = math.sqrt(sum(x * x for x in ortho))
        return [
            cos * b + math.sqrt(1 - cos * cos) * x / onorm
            for b, x in zip(base, ortho, strict=True)
        ]

    # 4 Products sharing the IDENTICAL stored mention context embedding, plus 2 Artifacts.
    prod_names = ("AlphaWidget", "BravoGadget", "CharlieDevice", "DeltaModule")
    art_names = ("EchoSpec", "FoxtrotSheet")
    for idx, surf in enumerate(prod_names):
        pinned[surf] = near_cosine(pinned["Existing Product 00"], 0.75, f"p-name-{idx}")
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, embedding) "
            "VALUES (%s, 'Product', %s, %s, %s, %s::vector)",
            (chunk_id, surf, surf.casefold(), f"We ship {surf}.", vector_literal(shared_prod_ctx)),
        )
    for idx, surf in enumerate(art_names):
        pinned[surf] = near_cosine(pinned["Existing Artifact 00"], 0.75, f"a-name-{idx}")
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, embedding) "
            "VALUES (%s, 'Artifact', %s, %s, %s, %s::vector)",
            (chunk_id, surf, surf.casefold(), f"See {surf}.", vector_literal(shared_art_ctx)),
        )
    db.commit()

    monkeypatch.setattr(
        embed_mod,
        "_post_embeddings",
        lambda texts, settings: ([[0.01] * settings.brain_embed_dims for _ in texts], {}),
    )
    monkeypatch.setattr(
        resolve_mod,
        "embed_names",
        lambda names, settings, usage: [pinned.get(n, _unit(f"fb:{n}")) for n in names],
    )

    barrier = threading.Barrier(6, timeout=5)

    def fake_post_chat(
        messages: list[dict[str, Any]], settings: Any, max_tokens: int = 4000
    ) -> dict[str, Any]:
        del settings, max_tokens
        prompt = str(messages[-1]["content"])
        if "CANDIDATES:" not in prompt:
            return {
                "choices": [{"message": {"content": json.dumps({"canonical_name": "X", "description": "D"})}}],
                "usage": {"total_tokens": 10},
            }
        barrier.wait()
        return {
            "choices": [{"message": {"content": json.dumps({"same_as": None, "confidence": 0.0, "reason": "diff"})}}],
            "usage": {"total_tokens": 10},
        }

    monkeypatch.setattr(resolve_mod, "_post_chat", fake_post_chat)

    stats = resolve_mod.run_resolve()
    assert stats["new"] == 6
    assert stats["judge_calls"] == 6
    assert db.execute("SELECT count(*) FROM cmap.mention WHERE entity_id IS NULL").fetchone()[0] == 0
    get_settings.cache_clear()
