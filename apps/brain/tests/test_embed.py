"""Embedding batches land in ``cmap.chunk.embedding`` (plan step 3)."""

from __future__ import annotations

import pytest
from conftest import fake_embeddings
from psycopg.errors import CheckViolation

from brain import embed as embed_mod
from brain.embed import EMBED_BATCH, EmbedError, embed_and_store, embed_texts


def test_embed_batches_64_per_call(monkeypatch) -> None:
    """Embedding sends at most 64 texts per API call, in order."""
    calls = fake_embeddings(monkeypatch)
    texts = [f"chunk number {index}" for index in range(130)]
    vectors = embed_texts(texts)
    assert [len(batch) for batch in calls] == [64, 64, 2]
    assert [batch[0] for batch in calls] == [texts[0], texts[64], texts[128]]
    assert len(vectors) == 130
    assert all(len(vector) == 1024 for vector in vectors)


def test_embed_and_store_writes_vector(monkeypatch, db) -> None:
    """embed_and_store writes a 1024-dimension pgvector for every chunk."""
    fake_embeddings(monkeypatch)
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('text', 'embed test', 'cmap/embed-test/a.txt', 'sha-embed', 10) "
        "RETURNING id::text"
    ).fetchone()[0]
    chunk_id = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, 'the buyer waits on sign-off', 5) "
        "RETURNING id::text",
        (source_id,),
    ).fetchone()[0]
    db.commit()

    embed_and_store([(chunk_id, "the buyer waits on sign-off")])

    row = db.execute(
        "SELECT vector_dims(embedding), embedding::text FROM cmap.chunk WHERE id = %s",
        (chunk_id,),
    ).fetchone()
    assert row[0] == 1024
    assert row[1].startswith("[")


def test_embed_rejects_wrong_dims(monkeypatch) -> None:
    """A provider returning the wrong dimension count is an error."""
    def _post_embeddings(texts, settings):
        del settings
        return [[0.0] for _ in texts], {}

    monkeypatch.setattr(embed_mod, "_post_embeddings", _post_embeddings)
    with pytest.raises(EmbedError):
        embed_texts(["one chunk"])


def test_embed_batch_constant() -> None:
    """The plan's 64-chunks-per-call batch is what the code uses."""
    assert EMBED_BATCH == 64


@pytest.fixture
def embedding_chunks(db):
    """Create 130 unembedded chunks to cross either proposed batch boundary."""
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('text', 'embedding batches', 'cmap/embed-test/batches.txt', 'sha-batches', 10) "
        "RETURNING id"
    ).fetchone()[0]
    rows = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "SELECT %s, n, '{}'::jsonb, n::text, 1 FROM generate_series(0, 129) n "
        "RETURNING id::text, text",
        (source_id,),
    ).fetchall()
    db.commit()
    return sorted(rows, key=lambda row: int(row[1]))


def _one_hot(text):
    vector = [0.0] * 1024
    vector[int(text)] = 1.0
    return vector


def _stored_embeddings(db):
    return db.execute(
        "SELECT id::text, embedding::real[] FROM cmap.chunk ORDER BY ordinal"
    ).fetchall()


def test_embedding_batch_preserves_pairing(monkeypatch, db, embedding_chunks) -> None:
    def unexpected_work(*args):
        pytest.fail("Empty input performed provider or database work")

    with monkeypatch.context() as empty:
        empty.setattr(embed_mod, "get_pool", unexpected_work)
        empty.setattr(embed_mod, "_post_embeddings", unexpected_work)
        embed_and_store([])

    calls = []

    def post_embeddings(texts, settings):
        calls.append(texts)
        return [_one_hot(text) for text in texts], {"embedding_tokens": len(texts) * 3}

    monkeypatch.setattr(embed_mod, "_post_embeddings", post_embeddings)
    first_id = embedding_chunks[0][0]
    last_id = embedding_chunks[-1][0]
    missing_id = "ffffffff-ffff-ffff-ffff-ffffffffffff"
    chunks = [
        (last_id, "130"),
        *reversed(embedding_chunks),
        (missing_id, "131"),
        (last_id, "132"),
        (first_id, "133"),
    ]
    usage = {"embedding_tokens": 1}
    embed_and_store(chunks, usage=usage)

    assert [len(batch) for batch in calls] == [64, 64, 6]
    assert [text for batch in calls for text in batch] == [text for _, text in chunks]
    assert usage == {"embedding_batches": 3, "embedding_tokens": 403}
    expected = dict(chunks)
    assert _stored_embeddings(db) == [
        (chunk_id, _one_hot(expected[chunk_id])) for chunk_id, _ in embedding_chunks
    ]


def test_embedding_failure_rolls_back_all_batches(monkeypatch, db, embedding_chunks) -> None:
    def post_embeddings(texts, settings):
        return [_one_hot(text) for text in texts], {}

    def wrong_dims(texts, settings):
        vectors, usage = post_embeddings(texts, settings)
        if texts[0] == "128":
            vectors[-1] = [1.0]
        return vectors, usage

    def wrong_count(texts, settings):
        vectors, usage = post_embeddings(texts, settings)
        if texts[0] == "128":
            vectors.pop()
        return vectors, usage

    def unexpected_pool():
        pytest.fail("Invalid embeddings reached the database")

    unembedded = [(chunk_id, None) for chunk_id, _ in embedding_chunks]
    with monkeypatch.context() as invalid:
        invalid.setattr(embed_mod, "get_pool", unexpected_pool)
        invalid.setattr(embed_mod, "_post_embeddings", wrong_dims)
        with pytest.raises(EmbedError, match="dimensions"):
            embed_and_store(embedding_chunks)
        invalid.setattr(embed_mod, "_post_embeddings", wrong_count)
        with pytest.raises(EmbedError, match="count"):
            embed_and_store(embedding_chunks)
    assert _stored_embeddings(db) == unembedded

    monkeypatch.setattr(embed_mod, "_post_embeddings", post_embeddings)
    # PostgreSQL rejects a row after at least one write has succeeded
    # inside the transaction, for both 64- and 128-row batches.
    db.execute(
        "ALTER TABLE cmap.chunk ADD CONSTRAINT test_embedding_failure "
        "CHECK (ordinal <> 128 OR embedding IS NULL) NOT VALID"
    )
    db.commit()
    try:
        with pytest.raises(CheckViolation, match="test_embedding_failure"):
            embed_and_store(embedding_chunks)
        assert _stored_embeddings(db) == unembedded
    finally:
        db.execute("ALTER TABLE cmap.chunk DROP CONSTRAINT test_embedding_failure")
        db.commit()

    embed_and_store(embedding_chunks)
    assert _stored_embeddings(db) == [
        (chunk_id, _one_hot(text)) for chunk_id, text in embedding_chunks
    ]


def test_embed_429_respects_retry_after_and_parallel_preserves_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """429 Retry-After delays retries and parallel embed_texts keeps exact order."""
    import httpx

    from brain.config import Settings

    delays: list[float] = []
    attempts = {"n": 0}

    def fake_req(payload, settings):
        del settings
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(429, text="rate limit", headers={"Retry-After": "4"})
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": i, "embedding": [float(t[-3:])] * 4}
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

    s = Settings(openrouter_api_key="ok", brain_embed_dims=4)
    usage: dict[str, int] = {}
    texts = [f"item-{i:03d}" for i in range(135)]
    vecs = embed_texts(texts, settings=s, usage=usage, max_workers=4)
    assert len(vecs) == 135
    assert vecs == [[float(i)] * 4 for i in range(135)]
    assert delays == [4.0]
    assert usage == {"embedding_batches": 3, "embedding_tokens": 135}


def test_embedding_billing_refusal_is_recognised_by_the_worker(monkeypatch) -> None:
    """Its text says neither "HTTP 402" nor a known credit phrase (#2503)."""
    import httpx

    from brain.config import Settings
    from brain.extract.relations import _is_billing_error

    monkeypatch.setattr(embed_mod, "stage_model", lambda *_a: "voyageai/voyage-4-lite")
    monkeypatch.setattr(embed_mod, "_embeddings_payload", lambda *_a: {})
    monkeypatch.setattr(embed_mod, "_embeddings_request", lambda *_a: httpx.Response(402, text="Top up."))
    monkeypatch.setattr(embed_mod, "log_openrouter_call", lambda **_kw: None)
    monkeypatch.setattr(embed_mod, "report_billing_refusal", lambda *_a: None)
    with pytest.raises(EmbedError) as refused:
        embed_mod._post_embeddings_once(["text"], Settings(openrouter_api_key="k"))
    assert _is_billing_error(refused.value)
