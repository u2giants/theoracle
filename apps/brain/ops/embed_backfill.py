# mypy: disallow_any_generics, disallow_subclassing_any, disallow_untyped_calls
# mypy: disallow_untyped_defs, disallow_incomplete_defs, check_untyped_defs, disallow_untyped_decorators
# mypy: warn_redundant_casts, warn_unused_ignores, warn_return_any, no_implicit_reexport
# mypy: strict_equality, extra_checks, allow_redefinition
"""Deduplicated, budget-capped backfill of ops.evidence_span embeddings via POP Admin ops_embed.

Resolves the live ops_embed model dynamically from POP Admin, deduplicates identical
span texts before calling OpenRouter (cutting cost and runtime >50% on quoted email
chains), logs every call to ai_cost_daily, and optionally drops and rebuilds the
HNSW index concurrently for fast, high-recall bulk loading.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import time
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from psycopg import Connection
from psycopg.rows import TupleRow

from brain import embed
from brain.config import Settings, get_settings, openrouter_api_key
from brain.intake.spend import usd_per_token
from brain.llm import (
    classify_call_error,
    is_billing_refusal,
    log_openrouter_call,
)
from brain.seats import ops_seat
from ops.db import connect

logger = logging.getLogger(__name__)

DEFAULT_MAX_USD = Decimal("15.00")
MAX_SPAN_CHARS = 12_000
MAX_BATCH_TEXTS = 64
MAX_BATCH_CHARS = 40_000
RETRY_ATTEMPTS = 5

_TRANSIENT_400_MARKERS = (
    "context deadline exceeded",
    "client.timeout",
    "timed out",
    "timeout",
    "temporarily unavailable",
    "bad gateway",
    "gateway timeout",
    "overloaded",
)


def _is_transient_provider_error(status_code: int, body_text: str) -> bool:
    """OpenRouter occasionally wraps upstream timeouts inside HTTP 400."""
    if status_code != 400:
        return False
    lower = body_text.lower()
    return any(marker in lower for marker in _TRANSIENT_400_MARKERS)


BatchResult = tuple[list[list[float]], Decimal | None]
EmbedBatchFn = Callable[[list[str]], BatchResult]

# Q49/Q51: only revisions copied by history_bridge, with a surviving copy.
_HISTORY_SQL = """
    r.raw_meta->>'bridged_from' IN ('cmap.source', 'cmap.intake_item')
    AND EXISTS (
        SELECT 1 FROM ops.evidence_occurrence o
        WHERE o.evidence_id = i.id AND o.usable AND o.revoked_at IS NULL
    )
"""

_ORIGIN_PRIORITY_SQL = """
CASE i.origin
    WHEN 'business_rule' THEN 1
    WHEN 'workspace_doc' THEN 2
    WHEN 'clickup_doc_restricted' THEN 3
    WHEN 'uploaded_file_restricted' THEN 4
    WHEN 'clickup_public_task' THEN 5
    WHEN 'clickup_private_file' THEN 6
    WHEN 'teams_file' THEN 7
    WHEN 'clickup_private_task' THEN 8
    WHEN 'teams_chat' THEN 9
    WHEN 'mail' THEN 10
    ELSE 20
END
"""


@dataclass
class EmbedBackfillResult:
    copied_existing: int = 0
    unique_embedded: int = 0
    spans_updated: int = 0
    batches_sent: int = 0
    total_usd: Decimal = Decimal("0")
    stopped_reason: str = "done"


def _extract_cost(body: dict[str, Any]) -> Decimal | None:
    usage = body.get("usage")
    if isinstance(usage, dict) and usage.get("cost") is not None:
        try:
            cost = Decimal(str(usage["cost"]))
            if cost.is_finite() and cost >= 0:
                return cost
        except InvalidOperation:
            pass
    return None


def make_openrouter_embedder(settings: Settings, model: str) -> EmbedBatchFn:
    """Create a thread-safe OpenRouter batch embedder with retries and cost logging."""
    api_key = openrouter_api_key(settings)
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is not set")
    request_url = f"{embed.OPENROUTER_BASE_URL}/embeddings"

    def split_batch(texts: list[str]) -> BatchResult:
        mid = len(texts) // 2
        left_v, left_usd = embed_batch(texts[:mid])
        right_v, right_usd = embed_batch(texts[mid:])
        usd = None if left_usd is None or right_usd is None else left_usd + right_usd
        return left_v + right_v, usd

    def embed_batch(texts: list[str]) -> BatchResult:
        payload = embed._embeddings_payload(texts, settings, model, input_type="document")
        provider_options = payload.get("provider")
        last_exc: Exception | None = None
        for attempt in range(RETRY_ATTEMPTS):
            if attempt:
                time.sleep(min(30.0, 1.5 * (2 ** (attempt - 1))))
            started = time.monotonic()
            try:
                response = httpx.post(
                    request_url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=payload,
                    timeout=90.0,
                )
            except httpx.HTTPError as exc:
                log_openrouter_call(
                    model=model,
                    caller="ops_embed_backfill",
                    started=started,
                    error_class=classify_call_error(exc, None),
                    base_url=embed.OPENROUTER_BASE_URL,
                    request_url=request_url,
                    task_scopes=embed.EMBED_SCOPES,
                    provider_options=provider_options,
                )
                last_exc = exc
                if isinstance(exc, httpx.TimeoutException) and len(texts) > 1 and attempt >= 1:
                    return split_batch(texts)
                continue
            if response.status_code != 200:
                log_openrouter_call(
                    model=model,
                    caller="ops_embed_backfill",
                    started=started,
                    response=response,
                    error_class=classify_call_error(None, response.status_code),
                    base_url=embed.OPENROUTER_BASE_URL,
                    request_url=request_url,
                    task_scopes=embed.EMBED_SCOPES,
                    provider_options=provider_options,
                )
                err = embed.EmbedError(
                    f"ops_embed_backfill HTTP {response.status_code}: {response.text[:200]}"
                )
                transient = _is_transient_provider_error(response.status_code, response.text)
                if not transient and (
                    response.status_code in (400, 401, 402, 403, 404) or is_billing_refusal(err)
                ):
                    raise err
                last_exc = err
                if transient and len(texts) > 1 and attempt >= 1:
                    return split_batch(texts)
                continue
            body = response.json()
            log_openrouter_call(
                model=model,
                caller="ops_embed_backfill",
                started=started,
                response=response,
                data=body,
                error_class=None,
                base_url=embed.OPENROUTER_BASE_URL,
                request_url=request_url,
                task_scopes=embed.EMBED_SCOPES,
                provider_options=provider_options,
            )
            vectors, _ = embed._parse_embeddings(body, texts)
            return vectors, _extract_cost(body)
        raise RuntimeError(f"ops_embed_backfill failed after {RETRY_ATTEMPTS} retries") from last_exc

    return embed_batch


def _copy_matching_existing_vectors(conn: Connection[TupleRow]) -> int:
    """Copy vectors at $0 for unembedded spans whose clipped text already has a vector."""
    cur = conn.execute(
        f"""
        WITH existing AS (
            SELECT DISTINCT ON (md5(left(span_text, {MAX_SPAN_CHARS})), left(span_text, {MAX_SPAN_CHARS}))
                   md5(left(span_text, {MAX_SPAN_CHARS})) AS text_md5,
                   left(span_text, {MAX_SPAN_CHARS}) AS clipped_text,
                   embedding
            FROM ops.evidence_span
            WHERE embedding IS NOT NULL AND span_text IS NOT NULL
        )
        UPDATE ops.evidence_span s
        SET embedding = e.embedding
        FROM existing e, ops.evidence_item i, ops.evidence_revision r
        WHERE s.embedding IS NULL
          AND s.evidence_id = i.id
          AND r.id = s.revision_id AND r.erased_at IS NULL
          AND {_HISTORY_SQL}
          AND i.retracted_at IS NULL AND NOT i.quarantined AND i.erased_at IS NULL
          AND i.origin <> 'teams_meeting'
          AND s.span_text IS NOT NULL AND length(btrim(s.span_text)) > 0
          AND md5(left(s.span_text, {MAX_SPAN_CHARS})) = e.text_md5
          AND left(s.span_text, {MAX_SPAN_CHARS}) = e.clipped_text
        """
    )
    return cur.rowcount or 0


def _collect_dedup_groups(
    conn: Connection[TupleRow],
    *,
    limit: int | None = None,
) -> list[tuple[str, list[int]]]:
    """Load eligible unembedded spans ordered by priority and group identical clipped texts."""
    groups: dict[str, tuple[str, list[int]]] = {}
    order: list[str] = []
    limit_sql = f" LIMIT {int(limit)}" if limit is not None else ""
    with conn.cursor(name="ops_embed_backfill_scan") as cur:
        cur.itersize = 10_000
        cur.execute(
            f"""
            SELECT s.id, left(s.span_text, {MAX_SPAN_CHARS})
            FROM ops.evidence_span s
            JOIN ops.evidence_revision r ON r.id = s.revision_id AND r.erased_at IS NULL
            JOIN ops.evidence_item i ON i.id = s.evidence_id
            WHERE s.embedding IS NULL
              AND s.span_text IS NOT NULL AND length(btrim(s.span_text)) > 0
              AND i.retracted_at IS NULL AND NOT i.quarantined AND i.erased_at IS NULL
              AND i.origin <> 'teams_meeting'
              AND {_HISTORY_SQL}
              AND r.revision_no = (
                  SELECT max(v.revision_no) FROM ops.evidence_revision v
                  WHERE v.evidence_id = i.id
              )
            ORDER BY {_ORIGIN_PRIORITY_SQL}, s.id
            {limit_sql}
            """
        )
        for span_id, clipped in cur:
            text = str(clipped)
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            entry = groups.get(digest)
            if entry is None:
                groups[digest] = (text, [int(span_id)])
                order.append(digest)
            else:
                entry[1].append(int(span_id))
    return [groups[key] for key in order]


def _pack_batches(
    groups: Sequence[tuple[str, list[int]]],
    *,
    max_texts: int = MAX_BATCH_TEXTS,
    max_chars: int = MAX_BATCH_CHARS,
) -> list[list[tuple[str, list[int]]]]:
    batches: list[list[tuple[str, list[int]]]] = []
    current: list[tuple[str, list[int]]] = []
    chars = 0
    for item in groups:
        text_len = len(item[0])
        if current and (len(current) >= max_texts or chars + text_len > max_chars):
            batches.append(current)
            current = []
            chars = 0
        current.append(item)
        chars += text_len
    if current:
        batches.append(current)
    return batches


def _write_vectors(
    conn: Connection[TupleRow],
    batch: Sequence[tuple[str, list[int]]],
    vectors: Sequence[Sequence[float]],
    dims: int,
) -> int:
    updates: list[tuple[str, int]] = []
    for (_, span_ids), vec in zip(batch, vectors, strict=True):
        if len(vec) != dims:
            raise embed.EmbedError(f"expected {dims} dimensions, received {len(vec)}")
        lit = embed.vector_literal(vec)
        for sid in span_ids:
            updates.append((lit, sid))
    if not updates:
        return 0
    updated = 0
    with conn.transaction(), conn.cursor() as cur:
        # Chunk VALUES into <=500 rows per UPDATE for predictable WAL and lock footprint.
        for start in range(0, len(updates), 500):
            chunk = updates[start : start + 500]
            placeholders = ",".join("(%s::public.halfvec(1024), %s::bigint)" for _ in chunk)
            params: list[object] = []
            for lit, sid in chunk:
                params.append(lit)
                params.append(sid)
            cur.execute(
                f"UPDATE ops.evidence_span AS s SET embedding = v.emb "
                f"FROM (VALUES {placeholders}) AS v(emb, id) "
                f"WHERE s.id = v.id AND s.embedding IS NULL",
                params,
            )
            updated += cur.rowcount or 0
    return updated


def run_embed_backfill(
    conn: Connection[TupleRow],
    *,
    embed_fn: EmbedBatchFn,
    dims: int = 1024,
    max_usd: Decimal = DEFAULT_MAX_USD,
    concurrency: int = 8,
    model: str | None = None,
    limit: int | None = None,
    batch_texts: int = MAX_BATCH_TEXTS,
    batch_chars: int = MAX_BATCH_CHARS,
) -> EmbedBackfillResult:
    """Backfill embeddings for eligible unembedded spans with deduplication and budget cap."""
    if not max_usd.is_finite() or max_usd < 0:
        raise ValueError("max_usd must be finite and nonnegative")
    result = EmbedBackfillResult()
    result.copied_existing = _copy_matching_existing_vectors(conn)
    if result.copied_existing:
        logger.info("ops_embed_backfill copied %d existing matching vectors at $0", result.copied_existing)

    # Server-side cursor requires a transaction; collect all groups first then close cursor.
    with conn.transaction():
        groups = _collect_dedup_groups(conn, limit=limit)
    if not groups:
        return result

    batches = _pack_batches(groups, max_texts=batch_texts, max_chars=batch_chars)
    total_unique = len(groups)
    total_spans = sum(len(ids) for _, ids in groups)
    logger.info(
        "ops_embed_backfill starting: unique_texts=%d total_spans=%d batches=%d max_usd=$%s concurrency=%d",
        total_unique,
        total_spans,
        len(batches),
        max_usd,
        concurrency,
    )

    # Reserve at the highest listed prompt rate before dispatch. One token
    # per UTF-8 byte plus per-input overhead conservatively bounds text cost.
    rate = None
    if model is not None:
        prices = usd_per_token(model)
        if prices is None:
            result.stopped_reason = "unknown_cost"
            return result
        rate = Decimal(str(prices[0]))
    started = time.monotonic()
    idx = 0
    in_flight: dict[Future[BatchResult], tuple[int, Decimal]] = {}
    reserved = Decimal("0")
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        while idx < len(batches) or in_flight:
            while (
                idx < len(batches)
                and len(in_flight) < max(1, concurrency)
                and result.stopped_reason == "done"
            ):
                texts = [text for text, _ in batches[idx]]
                available = max_usd - result.total_usd - reserved
                # An injected embedder without a quote gets one call at a time.
                hold = available if rate is None else rate * sum(len(t.encode()) + 8 for t in texts)
                if available <= 0 or hold > available:
                    if not in_flight:
                        result.stopped_reason = "budget_cap"
                    break
                fut = pool.submit(embed_fn, texts)
                in_flight[fut] = (idx, hold)
                reserved += hold
                idx += 1
                result.batches_sent += 1
            if not in_flight:
                break
            done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
            for fut in done:
                index, hold = in_flight.pop(fut)
                reserved -= hold
                batch = batches[index]
                try:
                    vectors, usd = fut.result()
                    if usd is None or not usd.is_finite() or usd < 0:
                        result.stopped_reason = "unknown_cost"
                    else:
                        result.total_usd += usd
                        if result.total_usd > max_usd and result.stopped_reason == "done":
                            result.stopped_reason = "budget_cap"
                    written = _write_vectors(conn, batch, vectors, dims)
                except Exception as exc:
                    result.stopped_reason = f"failed:{type(exc).__name__}"
                    logger.error("ops_embed_backfill batch failed: %s", exc)
                    continue
                result.unique_embedded += len(batch)
                result.spans_updated += written
                if result.batches_sent % 50 == 0 or result.unique_embedded == total_unique:
                    elapsed = max(0.1, time.monotonic() - started)
                    logger.info(
                        "ops_embed_backfill progress: batches=%d/%d unique=%d/%d spans=%d/%d usd=$%.4f rate=%.0f/s",
                        result.batches_sent,
                        len(batches),
                        result.unique_embedded,
                        total_unique,
                        result.spans_updated,
                        total_spans,
                        result.total_usd,
                        result.spans_updated / elapsed,
                    )
    return result


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Deduplicated Perplexity embedding backfill for ops.evidence_span.")
    parser.add_argument("--max-usd", type=Decimal, default=DEFAULT_MAX_USD)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--rebuild-hnsw", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    settings = get_settings()
    model, _ = ops_seat(settings, "ops_embed")
    if not model:
        raise RuntimeError("POP Admin ops_embed seat is not configured")
    logger.info("ops_embed_backfill resolved POP Admin ops_embed seat: %s", model)
    embed_fn = make_openrouter_embedder(settings, model)

    dsn = settings.database_url
    with connect(dsn) as conn:
        conn.autocommit = True
        dropped = False
        try:
            if args.rebuild_hnsw:
                logger.info("ops_embed_backfill dropping ops.evidence_span_embedding_idx for fast HOT bulk update")
                conn.execute("DROP INDEX CONCURRENTLY IF EXISTS ops.evidence_span_embedding_idx")
                dropped = True
            res = run_embed_backfill(
                conn,
                embed_fn=embed_fn,
                dims=settings.brain_embed_dims,
                max_usd=args.max_usd,
                concurrency=args.concurrency,
                model=model,
                limit=args.limit,
            )
            print(res, flush=True)
            if res.stopped_reason != "done":
                raise SystemExit(1)
        finally:
            if dropped:
                logger.info("ops_embed_backfill rebuilding ops.evidence_span_embedding_idx CONCURRENTLY (4GB work mem)")
                conn.execute("SET maintenance_work_mem = '4GB'")
                conn.execute("SET max_parallel_maintenance_workers = 4")
                conn.execute(
                    "CREATE INDEX CONCURRENTLY IF NOT EXISTS evidence_span_embedding_idx "
                    "ON ops.evidence_span USING hnsw (embedding public.halfvec_cosine_ops)"
                )
                conn.execute("ANALYZE ops.evidence_span")
                logger.info("ops_embed_backfill HNSW rebuild and ANALYZE complete")


if __name__ == "__main__":
    main()
