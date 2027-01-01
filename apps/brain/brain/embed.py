"""Chunk embeddings via the OpenRouter embeddings endpoint (plan step 3).

Batches of 64 chunk texts per call; every vector is written to
``cmap.chunk.embedding``. The model id comes from ``BRAIN_EMBED_MODEL`` and
never from this code (plan §8). Transient provider failures are retried: a
live smoke issues tens of thousands of these calls (the step-8 open-question
dedupe re-embeds the queue per question) and one 502 used to kill the run.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from brain.config import Settings, get_settings, openrouter_api_key
from brain.db import get_pool
from brain.llm import (
    _parse_provider_error,
    classify_call_error,
    is_billing_refusal,
    is_non_retryable_exception,
    is_non_retryable_http_error,
    log_openrouter_call,
    mark_non_retryable,
)
from brain.provider_registry import ProviderRegistryUnavailable, apply_to_payload
from brain.route_guard import billing_recovered, report_billing_refusal
from brain.seats import stage_model

logger = logging.getLogger(__name__)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
EMBED_BATCH = 64
EMBED_ATTEMPTS = 5
# Waits between tries, in seconds. A provider blip (the 2026-12-02 07:00 and
# 10:00 UTC bursts failed ~2,500 sources) used to burn all tries in a second.
EMBED_BACKOFF_SECONDS = 2.0
EMBED_MAX_RETRY_AFTER_SECONDS = 60.0


class EmbedError(RuntimeError):
    """Raised when the embeddings endpoint cannot embed a batch."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _parse_retry_after_seconds(response: httpx.Response) -> float | None:
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    raw = (
        headers.get("retry-after") if callable(getattr(headers, "get", None)) else None
    )
    if not isinstance(raw, str):
        return None
    try:
        return min(max(float(raw.strip()), 0.0), EMBED_MAX_RETRY_AFTER_SECONDS)
    except ValueError:
        return None


# Embeddings have their own scope. Shared "text" rules come from chat
# completion probes; an embedding-only model always fails those, and
# applying the resulting block here ignored the only embeddings provider
# (voyageai) and failed every embed call from 2026-12-11 (#768).
EMBED_SCOPES = ("embedding",)


def vector_literal(vector: Sequence[float]) -> str:
    """Return the pgvector text form of one embedding."""
    return "[" + ",".join(f"{value:.8g}" for value in vector) + "]"


def _post_embeddings(
    texts: list[str],
    settings: Settings,
) -> tuple[list[list[float]], dict[str, int]]:
    """POST one embeddings batch, retrying transient provider failures."""
    last_error: Exception | None = None
    for attempt in range(EMBED_ATTEMPTS):
        if attempt:
            base = EMBED_BACKOFF_SECONDS * 2 ** (attempt - 1)
            retry_after = getattr(last_error, "retry_after", None)
            delay = max(base, retry_after) if retry_after is not None else base
            time.sleep(delay)
        try:
            return _post_embeddings_once(texts, settings)
        except ProviderRegistryUnavailable as exc:
            raise EmbedError(str(exc)) from exc
        except (EmbedError, httpx.HTTPError) as exc:
            if is_non_retryable_exception(exc) or is_billing_refusal(exc):
                raise
            logger.warning("embeddings call failed: %s", exc)
            last_error = exc
    raise EmbedError("embeddings call failed after retries") from last_error


_DEFAULT_POST_EMBEDDINGS = _post_embeddings


def _post_embeddings_once(
    texts: list[str],
    settings: Settings,
) -> tuple[list[list[float]], dict[str, int]]:
    """POST one embeddings batch and return vectors plus token usage."""
    if openrouter_api_key(settings) is None:
        raise EmbedError("OPENROUTER_API_KEY is not set")
    model = stage_model(settings, "embed")
    if model is None:
        raise EmbedError("BRAIN_EMBED_MODEL is not set")
    payload = _embeddings_payload(texts, settings, model)
    # Log the routing actually sent (popcre/shared-db#7499).
    provider_options = payload.get("provider")
    started = time.monotonic()
    request_url = f"{OPENROUTER_BASE_URL}/embeddings"
    try:
        response = _embeddings_request(payload, settings)
    except httpx.HTTPError as exc:
        log_openrouter_call(
            model=model,
            caller="embed",
            started=started,
            error_class=classify_call_error(exc, None),
            base_url=OPENROUTER_BASE_URL,
            request_url=request_url,
            task_scopes=EMBED_SCOPES,
            provider_options=provider_options,
        )
        raise
    if response.status_code != 200:
        non_retryable, reason = is_non_retryable_http_error(response)
        _status, _type, err_code, _message, _retryable, request_id = _parse_provider_error(response)
        log_openrouter_call(
            model=model,
            caller="embed",
            started=started,
            response=response,
            error_class=classify_call_error(None, response.status_code),
            error_code=err_code or None,
            base_url=OPENROUTER_BASE_URL,
            request_url=request_url,
            task_scopes=EMBED_SCOPES,
            provider_options=provider_options,
        )
        retry_after = (
            _parse_retry_after_seconds(response)
            if response.status_code == 429
            else None
        )
        err = EmbedError(
            f"embeddings call failed: {response.status_code} {response.text[:200]}",
            retry_after=retry_after,
        )
        if non_retryable:
            mark_non_retryable(err, status_code=response.status_code, error_code=reason,
                               provider="openrouter", request_id=request_id)
        elif is_billing_refusal(err) or response.status_code == 402:
            err.http_status = 402  # type: ignore[attr-defined] # the job keeps its tries
            report_billing_refusal("openrouter", err, settings)
        raise err
    try:
        body = response.json()
    except ValueError:
        log_openrouter_call(
            model=model,
            caller="embed",
            started=started,
            response=response,
            error_class="invalid_json",
            base_url=OPENROUTER_BASE_URL,
            request_url=request_url,
            task_scopes=EMBED_SCOPES,
            provider_options=provider_options,
        )
        raise
    billing_recovered("openrouter")
    try:
        parsed = _parse_embeddings(body, texts)
    except EmbedError:
        data = body.get("data") if isinstance(body, dict) else None
        error_class = "empty" if not (isinstance(data, list) and data) else "other"
        log_openrouter_call(
            model=model,
            caller="embed",
            started=started,
            response=response,
            data=body,
            error_class=error_class,
            base_url=OPENROUTER_BASE_URL,
            request_url=request_url,
            task_scopes=EMBED_SCOPES,
            provider_options=provider_options,
        )
        raise
    log_openrouter_call(
        model=model,
        caller="embed",
        started=started,
        response=response,
        data=body,
        error_class=None,
        base_url=OPENROUTER_BASE_URL,
        request_url=request_url,
        task_scopes=EMBED_SCOPES,
        provider_options=provider_options,
    )
    return parsed


def _embeddings_payload(
    texts: list[str], settings: Settings, model: str
) -> dict[str, Any]:
    """Embeddings request body with the shared provider rules applied."""
    return apply_to_payload(
        {
            "model": model,
            "input": texts,
            # text-embedding-3-large defaults to 3072 dims; the schema and
            # BRAIN_EMBED_DIMS contract is 1024, so it must be asked for.
            "dimensions": settings.brain_embed_dims,
        },
        EMBED_SCOPES,
    )


def with_input_type(
    payload: dict[str, Any], model: str, input_type: str | None
) -> dict[str, Any]:
    """Attach provider-required input_type without altering 3-arg _embeddings_payload callers."""
    if not input_type:
        return payload
    lower = model.lower()
    if lower.startswith(("perplexity/", "voyageai/", "mongodb/voyage")):
        return {**payload, "input_type": input_type}
    if lower.startswith("cohere/"):
        return {
            **payload,
            "input_type": "search_query" if input_type == "query" else "search_document",
        }
    return payload


def _embeddings_request(payload: dict[str, Any], settings: Settings) -> httpx.Response:
    """POST one embeddings request to OpenRouter."""
    return httpx.post(
        f"{OPENROUTER_BASE_URL}/embeddings",
        headers={"Authorization": f"Bearer {openrouter_api_key(settings)}"},
        json=payload,
        timeout=120.0,
    )


def _parse_embeddings(
    body: Any, texts: list[str]
) -> tuple[list[list[float]], dict[str, int]]:
    """Vectors and token usage from an embeddings response body."""
    if not isinstance(body, dict):
        raise EmbedError("embeddings response is not a JSON object")
    data = body.get("data")
    if not isinstance(data, list) or len(data) != len(texts):
        raise EmbedError("embeddings response does not cover every input")
    for item in data:
        if not isinstance(item, dict):
            raise EmbedError("embeddings response item is not a JSON object")
    ordered = sorted(
        data,
        key=lambda item: (
            item["index"]
            if isinstance(item.get("index"), (int, float))
            and not isinstance(item.get("index"), bool)
            else 0
        ),
    )
    vectors: list[list[float]] = []
    for item in ordered:
        vector = item.get("embedding")
        if not isinstance(vector, list) or not vector:
            raise EmbedError("embeddings response item has no vector")
        try:
            vectors.append([float(value) for value in vector])
        except (TypeError, ValueError) as exc:
            raise EmbedError(
                "embeddings response vector contains non-numeric value"
            ) from exc
    reported = body.get("usage")
    tokens = reported.get("total_tokens") if isinstance(reported, dict) else None
    usage: dict[str, int] = {}
    if isinstance(tokens, int) and not isinstance(tokens, bool):
        usage["embedding_tokens"] = tokens
    return vectors, usage


def embed_texts(
    texts: Sequence[str],
    settings: Settings | None = None,
    usage: dict[str, int] | None = None,
    *,
    max_workers: int = 1,
) -> list[list[float]]:
    """Embed every text, 64 per API call, in order."""
    cfg = settings if settings is not None else get_settings()
    batches = [
        list(texts[start : start + EMBED_BATCH])
        for start in range(0, len(texts), EMBED_BATCH)
    ]
    if not batches:
        return []
    if max_workers <= 1 or len(batches) == 1:
        results = [_post_embeddings(batch, cfg) for batch in batches]
    else:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(batches))) as pool:
            results = list(
                pool.map(lambda batch: _post_embeddings(batch, cfg), batches)
            )
    vectors: list[list[float]] = []
    dims = cfg.brain_embed_dims
    for batch_vectors, batch_usage in results:
        for vector in batch_vectors:
            if len(vector) != dims:
                raise EmbedError(
                    f"embedding has {len(vector)} dimensions, expected {dims}"
                )
        vectors.extend(batch_vectors)
        if usage is not None:
            usage["embedding_batches"] = usage.get("embedding_batches", 0) + 1
            for key, value in batch_usage.items():
                usage[key] = usage.get(key, 0) + value
    return vectors


def store_vectors(
    conn: Any, chunk_ids: Sequence[str], vectors: Sequence[Sequence[float]]
) -> None:
    """Write ``cmap.chunk.embedding`` for each id. The caller commits."""
    if len(chunk_ids) != len(vectors):
        raise EmbedError("embedding count does not match chunk count")
    if len(chunk_ids) == 1:
        conn.execute(
            "UPDATE cmap.chunk SET embedding = %s::vector "
            "WHERE id = %s AND embedding IS DISTINCT FROM %s::vector",
            (vector_literal(vectors[0]), chunk_ids[0], vector_literal(vectors[0])),
        )
        return
    # UPDATE ... FROM requires one matching vector per chunk.
    # Assigning again keeps the last vector for a repeated chunk ID.
    by_id = dict(zip(chunk_ids, vectors, strict=True))
    pairs = list(by_id.items())
    for start in range(0, len(pairs), EMBED_BATCH):
        batch = pairs[start : start + EMBED_BATCH]
        conn.execute(
            "UPDATE cmap.chunk AS c SET embedding = v.embedding "
            "FROM unnest(%s::uuid[], %s::vector[]) AS v(id, embedding) "
            "WHERE c.id = v.id AND c.embedding IS DISTINCT FROM v.embedding",
            (
                [chunk_id for chunk_id, _ in batch],
                [vector_literal(vector) for _, vector in batch],
            ),
        )


def embed_and_store(
    chunks: Sequence[tuple[str, str]],
    settings: Settings | None = None,
    usage: dict[str, int] | None = None,
) -> None:
    """Embed ``(chunk_id, text)`` pairs and write ``cmap.chunk.embedding``."""
    if not chunks:
        return
    cfg = settings if settings is not None else get_settings()
    vectors = embed_texts([text for _, text in chunks], cfg, usage)
    # Checked before a connection is taken: nothing invalid reaches the database.
    if len(chunks) != len(vectors):
        raise EmbedError("embedding count does not match chunk count")
    pool = get_pool()
    with pool.connection() as conn:
        store_vectors(conn, [chunk_id for chunk_id, _ in chunks], vectors)
        conn.commit()
