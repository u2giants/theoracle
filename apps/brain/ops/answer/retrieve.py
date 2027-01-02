"""Operational SQL templates. Every publishable assertion carries source receipts."""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from itertools import zip_longest
from typing import Annotated, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.rows import TupleRow
from pydantic import Field, ValidationError

from ops.answer.verify import (
    PRIVATE_ORIGINS,
    Coverage,
    PrivateOrigin,
    PrivateReference,
    Recorded,
    Said,
    SaidOrigin,
    SourceSystem,
    Verified,
    WorkedOut,
)
from ops.answer.verify import (
    Sentence as BaseSentence,
)
from ops.db import ledger_access
from ops.events_sync import APPROVAL_STAGES
from ops.graph_store import Citation as GraphCitation
from ops.traversal import BlastRadiusHop, blast_radius_bfs

type DB = Connection[TupleRow]
type Citation = SaidReceipt | Said | PrivateReference | Recorded | WorkedOut


class SaidReceipt(Said):
    said_by: str


class Sentence(BaseSentence):
    citations: Annotated[list[Citation], Field(min_length=1)]


def verified(
    finding: str, citation: Citation,
    evidence_id: int, *, certified: bool = False,
) -> Verified:
    return Verified(Sentence(finding=finding, citations=[citation],
                             badge="Certified Business Rule" if certified else "Observed Practice"),
                    (evidence_id,))


_SYSTEMS: dict[str, SourceSystem] = {"designflow": "DesignFlow", "coldlion": "ColdLion", "clickup": "ClickUp"}
_QUOTABLE = {"workspace_doc", "business_rule", "clickup_public_task",
             "clickup_doc_restricted", "uploaded_file_restricted"}
_WORK_KINDS = ["item", "sales_order", "production_po", "sample_batch", "approval_submission", "shipment"]
_NEW_YORK = ZoneInfo("America/New_York")
_TOKENS = re.compile(r"\w+(?:[./#-]\w+)*#?", re.ASCII)
_NON_CODE = re.compile(
    r"\d+(?:\.\d+)?[\s-]*(?:days?\b|weeks?\b|months?\b|years?\b|hours?\b|天|周|个月|年|小时)"
    r"|[23]D\s+sampling\b",
    re.IGNORECASE,
)


def resolve(conn: DB, keys: Sequence[str]) -> tuple[int, ...]:
    if not keys:
        return ()
    return tuple(row[0] for row in conn.execute(
        """
        SELECT min(i.node_id) FROM ops.identifier i
        JOIN ops.node n ON n.id = i.node_id AND n.active
        WHERE i.normalized_code = ANY(%s) AND i.valid_from <= now()
          AND (i.valid_to IS NULL OR now() < i.valid_to)
          AND n.kind = ANY(%s) AND i.namespace NOT LIKE 'clickup.%%'
        GROUP BY i.normalized_code HAVING count(DISTINCT i.node_id) = 1
        ORDER BY min(i.node_id)
        """, ([key.strip().lower() for key in keys], _WORK_KINDS),
    ))


def question_keys(question: str) -> list[str]:
    keys = []
    for token in _TOKENS.finditer(question):
        value = token[0]
        if not (any(ch.isdigit() for ch in value) and any(ch.isalpha() for ch in value)
                or value.isdigit() and len(value) >= 4):
            continue
        if re.fullmatch(r"\d+(?:\.\d+)?", token[0]) and not re.search(
            r"(?:\b(?:PO|SO|SKU|order|item|shipment|code)|#)\s*$", question[:token.start()], re.I,
        ):
            continue
        non_code = _NON_CODE.match(question, token.start())
        if non_code is None or non_code.end() < token.end():
            keys.append(value)
    return keys


def roles(conn: DB, employee: UUID | None) -> tuple[tuple[str, str | None], ...]:
    if employee is None:
        return ()
    return tuple((row[0], row[1]) for row in conn.execute(
        """
        SELECT DISTINCT r.display_name, d.display_name
        FROM ops.identifier i JOIN ops.node p ON p.id = i.node_id AND p.active
        JOIN ops.role_assignment a ON a.person_node_id = p.id
        JOIN ops.node r ON r.id = a.role_node_id AND r.active
        LEFT JOIN ops.node d ON d.id = a.department_node_id AND d.active
        WHERE i.namespace = 'directory.employee' AND i.normalized_code = %s
          AND i.valid_from <= now() AND (i.valid_to IS NULL OR now() < i.valid_to)
          AND a.valid_from <= now() AND (a.valid_to IS NULL OR now() < a.valid_to)
        ORDER BY 1, 2
        """, (str(employee),),
    ))


# Employee-facing quotable search narrows to quotable origins first so RLS never
# scans hundreds of thousands of private communication spans.
_HYBRID_QUOTABLE = """
WITH query AS (
    SELECT websearch_to_tsquery('pg_catalog.simple', %(q)s) AS ts,
           lower(%(q)s) AS phrase
), allowed_items AS MATERIALIZED (
    SELECT i.id, i.origin, i.external_id
    FROM ops.evidence_item i
    WHERE i.origin IN ('workspace_doc', 'business_rule', 'clickup_public_task',
                       'clickup_doc_restricted', 'uploaded_file_restricted')
      AND (%(file_id)s::bigint IS NULL OR i.id = %(file_id)s)
), eligible AS MATERIALIZED (
    SELECT s.id, s.evidence_id, s.fts, s.embedding, s.span_text,
           i.origin, coalesce(s.said_at, r.recorded_at) AS said_at,
           true AS raw_display_allowed, s.said_by,
           (lower(i.external_id) = lower(%(q)s) OR
            lower(coalesce(r.raw_meta->>'title', r.raw_meta->>'filename', '')) = lower(%(q)s)) AS exact,
           lower(coalesce(r.raw_meta->>'title', r.raw_meta->>'filename', '')) AS title,
           i.origin = 'business_rule' AND EXISTS (
               SELECT FROM ops.expectation_version x
               WHERE x.expectation_kind = 'business_rule' AND x.source_ref = i.external_id
                 AND x.rule_payload_json->>'status' = 'settled'
                 AND x.valid_from <= now() AND (x.valid_to IS NULL OR now() < x.valid_to)
           ) AS certified
    FROM allowed_items i
    JOIN LATERAL (
        SELECT id, recorded_at, erased_at, raw_meta FROM ops.evidence_revision
        WHERE evidence_id = i.id ORDER BY revision_no DESC LIMIT 1
    ) r ON r.erased_at IS NULL
    JOIN ops.evidence_span s ON s.evidence_id = i.id AND s.revision_id = r.id
    WHERE s.span_text IS NOT NULL
      AND (%(scope)s::text IS NULL OR s.span_text ~* %(scope)s)
      AND (%(after)s::bigint IS NULL OR s.id > %(after)s)
), lexical AS (
    SELECT id, row_number() OVER (
        ORDER BY exact DESC, text_rank + greatest(span_similarity, title_similarity, contains_phrase::int) DESC, id
    ) AS rank
    FROM (
        SELECT e.id, e.exact, ts_rank_cd(e.fts, q.ts) AS text_rank,
               public.word_similarity(q.phrase, lower(e.span_text)) AS span_similarity,
               public.word_similarity(q.phrase, e.title) AS title_similarity,
               strpos(lower(e.span_text), q.phrase) > 0 AS contains_phrase
        FROM eligible e CROSS JOIN query q
    ) scored
    WHERE exact OR text_rank > 0.05 OR contains_phrase OR title_similarity >= 0.45
       OR span_similarity >= 0.45 OR %(file_id)s IS NOT NULL
    ORDER BY rank LIMIT 60
), semantic AS (
    SELECT id, row_number() OVER (
        ORDER BY embedding OPERATOR(public.<=>) %(vector)s::public.halfvec, id
    ) AS rank
    FROM eligible
    WHERE %(vector)s::public.halfvec IS NOT NULL AND embedding IS NOT NULL
      AND (embedding OPERATOR(public.<=>) %(vector)s::public.halfvec) <= 0.65
    ORDER BY rank LIMIT 60
), fused AS (
    SELECT id, sum(1.0 / (60 + rank)) AS score
    FROM (SELECT * FROM lexical UNION ALL SELECT * FROM semantic) rankings
    GROUP BY id ORDER BY score DESC, id LIMIT 60
)
SELECT e.id, e.evidence_id, e.origin, e.said_at, e.raw_display_allowed,
       e.span_text, e.certified, e.said_by
FROM fused f JOIN eligible e USING (id) ORDER BY e.exact DESC, f.score DESC, f.id
"""

# Indexed candidate narrowing for private-channel and unrestricted searches over large corpora.
_HYBRID_QUERY = """
WITH query AS (
    SELECT websearch_to_tsquery('pg_catalog.simple', %(q)s) AS ts,
           CASE WHEN %(work_keys_q)s::text IS NOT NULL
                THEN websearch_to_tsquery('pg_catalog.simple', %(work_keys_q)s)
           END AS key_ts,
           lower(%(q)s) AS phrase,
           %(like_pattern)s::text AS like_pattern
), candidate_ids AS (
"""

_HYBRID_CANDIDATES = """
    (
        SELECT s.id
        FROM ops.evidence_span s
        WHERE %(file_id)s::bigint IS NOT NULL AND s.evidence_id = %(file_id)s
          AND s.span_text IS NOT NULL
          AND (%(after)s::bigint IS NULL OR s.id > %(after)s)
        ORDER BY s.id LIMIT 200
    )
    UNION
    (
        SELECT s.id
        FROM ops.evidence_span s CROSS JOIN query q
        WHERE %(file_id)s::bigint IS NULL AND s.span_text IS NOT NULL
          AND s.fts @@ q.ts
          AND (%(after)s::bigint IS NULL OR s.id > %(after)s)
        ORDER BY ts_rank_cd(s.fts, q.ts) DESC, s.id LIMIT 300
    )
    UNION
    (
        SELECT s.id
        FROM ops.evidence_span s CROSS JOIN query q
        WHERE %(file_id)s::bigint IS NULL AND s.span_text IS NOT NULL
          AND q.key_ts IS NOT NULL AND s.fts @@ q.key_ts
          AND (%(after)s::bigint IS NULL OR s.id > %(after)s)
        ORDER BY ts_rank_cd(s.fts, q.key_ts) DESC, s.id LIMIT 300
    )
    UNION
    (
        SELECT s.id
        FROM ops.evidence_span s CROSS JOIN query q
        WHERE %(file_id)s::bigint IS NULL AND s.span_text IS NOT NULL
          AND length(q.phrase) >= 2 AND length(q.phrase) <= 48
          AND lower(s.span_text) LIKE q.like_pattern ESCAPE E'\\\\'
          AND (%(after)s::bigint IS NULL OR s.id > %(after)s)
        ORDER BY s.id LIMIT 200
    )
    UNION
    (
        SELECT s.id
        FROM ops.evidence_item i
        JOIN ops.evidence_revision r ON r.evidence_id = i.id AND r.erased_at IS NULL
        JOIN ops.evidence_span s ON s.evidence_id = i.id AND s.revision_id = r.id AND s.span_text IS NOT NULL
        CROSS JOIN query q
        WHERE %(file_id)s::bigint IS NULL AND NOT %(private_only)s
          AND i.origin IN ('workspace_doc', 'business_rule', 'clickup_public_task',
                           'clickup_doc_restricted', 'uploaded_file_restricted')
          AND (lower(i.external_id) = q.phrase
               OR lower(coalesce(r.raw_meta->>'title', r.raw_meta->>'filename', '')) = q.phrase
               OR public.word_similarity(
                    q.phrase, lower(coalesce(r.raw_meta->>'title', r.raw_meta->>'filename', ''))
                  ) >= 0.45
               OR public.word_similarity(q.phrase, lower(s.span_text)) >= 0.45
               OR strpos(lower(s.span_text), q.phrase) > 0)
          AND (%(after)s::bigint IS NULL OR s.id > %(after)s)
        LIMIT 200
    )
    UNION
    (
        SELECT id FROM (
            SELECT s.id, (s.embedding OPERATOR(public.<=>) %(vector)s::public.halfvec) AS dist
            FROM ops.evidence_span s
            WHERE %(vector)s::public.halfvec IS NOT NULL AND s.embedding IS NOT NULL
              AND s.span_text IS NOT NULL
              AND (%(file_id)s::bigint IS NULL OR s.evidence_id = %(file_id)s)
              AND (%(after)s::bigint IS NULL OR s.id > %(after)s)
            ORDER BY s.embedding OPERATOR(public.<=>) %(vector)s::public.halfvec
            LIMIT 200
        ) sem
        WHERE sem.dist <= 0.65
    )
"""

# Only retry a miss. The commutator uses evidence_span_trgm_idx with the
# indexed expression on the left (psycopg escapes the operator's percent).
_FUZZY_CANDIDATES = """
    SELECT s.id
    FROM ops.evidence_span s CROSS JOIN query q
    WHERE s.span_text IS NOT NULL
      AND lower(s.span_text) OPERATOR(public.%%>) q.phrase
      AND (%(after)s::bigint IS NULL OR s.id > %(after)s)
      AND (%(scope)s::text IS NULL OR s.span_text ~* %(scope)s)
    ORDER BY public.word_similarity(q.phrase, lower(s.span_text)) DESC, s.id LIMIT 200
"""

_HYBRID_RANK = """
), eligible AS MATERIALIZED (
    SELECT s.id, s.evidence_id, s.fts, s.embedding, s.span_text,
           i.origin, coalesce(s.said_at, r.recorded_at) AS said_at,
           a.raw_display_allowed, CASE WHEN a.raw_display_allowed THEN s.said_by END AS said_by,
           (a.raw_display_allowed AND (lower(i.external_id) = lower(%(q)s) OR
            lower(coalesce(r.raw_meta->>'title', r.raw_meta->>'filename', '')) = lower(%(q)s))) AS exact,
           CASE WHEN a.raw_display_allowed
                THEN lower(coalesce(r.raw_meta->>'title', r.raw_meta->>'filename', '')) ELSE '' END AS title,
           i.origin = 'business_rule' AND EXISTS (
               SELECT FROM ops.expectation_version x
               WHERE x.expectation_kind = 'business_rule' AND x.source_ref = i.external_id
                 AND x.rule_payload_json->>'status' = 'settled'
                 AND x.valid_from <= now() AND (x.valid_to IS NULL OR now() < x.valid_to)
           ) AS certified
    FROM candidate_ids c
    JOIN ops.evidence_span s ON s.id = c.id
    JOIN ops.evidence_item i ON i.id = s.evidence_id
    JOIN ops.evidence_revision r ON r.id = s.revision_id AND r.erased_at IS NULL
    CROSS JOIN LATERAL ops.evidence_access(i.id, %(employee)s) a
    WHERE a.usable_for_reasoning AND s.span_text IS NOT NULL
      AND (%(scope)s::text IS NULL OR s.span_text ~* %(scope)s)
      AND (NOT %(private_only)s OR NOT a.raw_display_allowed)
      AND (%(file_id)s::bigint IS NULL OR i.id = %(file_id)s AND a.raw_display_allowed)
      AND (%(after)s::bigint IS NULL OR s.id > %(after)s)
      AND r.revision_no = (SELECT max(v.revision_no) FROM ops.evidence_revision v WHERE v.evidence_id = i.id)
), lexical AS (
    SELECT id, row_number() OVER (
        ORDER BY exact DESC, text_rank + greatest(span_similarity, title_similarity, contains_phrase::int) DESC, id
    ) AS rank
    FROM (
        SELECT e.id, e.exact, ts_rank_cd(e.fts, q.ts) AS text_rank,
               public.word_similarity(q.phrase, lower(e.span_text)) AS span_similarity,
               public.word_similarity(q.phrase, e.title) AS title_similarity,
               strpos(lower(e.span_text), q.phrase) > 0 AS contains_phrase
        FROM eligible e CROSS JOIN query q
    ) scored
    WHERE exact OR text_rank > 0.05 OR contains_phrase OR title_similarity >= 0.45
       OR span_similarity >= 0.45 OR %(file_id)s IS NOT NULL
    ORDER BY rank LIMIT 60
), semantic AS (
    SELECT id, row_number() OVER (
        ORDER BY embedding OPERATOR(public.<=>) %(vector)s::public.halfvec, id
    ) AS rank
    FROM eligible
    WHERE %(vector)s::public.halfvec IS NOT NULL AND embedding IS NOT NULL
      AND (embedding OPERATOR(public.<=>) %(vector)s::public.halfvec) <= 0.65
    ORDER BY rank LIMIT 60
), fused AS (
    SELECT id, sum(1.0 / (60 + rank)) AS score
    FROM (SELECT * FROM lexical UNION ALL SELECT * FROM semantic) rankings
    GROUP BY id ORDER BY score DESC, id LIMIT 60
)
SELECT e.id, e.evidence_id, e.origin, e.said_at, e.raw_display_allowed,
       CASE WHEN e.raw_display_allowed THEN e.span_text END, e.certified, e.said_by
FROM fused f JOIN eligible e USING (id) ORDER BY e.exact DESC, f.score DESC, f.id
"""


_HYBRID = _HYBRID_QUERY + _HYBRID_CANDIDATES + _HYBRID_RANK
_FUZZY = _HYBRID_QUERY + _FUZZY_CANDIDATES + _HYBRID_RANK


def _said(
    span_id: int, evidence_id: int, origin: str, said_at: datetime, raw: bool, quote: str | None,
    said_by: str | None,
) -> SaidReceipt | Said | PrivateReference | None:
    if not raw and origin in PRIVATE_ORIGINS:
        return PrivateReference(
            evidence_id=evidence_id, raw_withheld=True, origin=cast(PrivateOrigin, origin), said_at=said_at,
        )
    if raw and origin in _QUOTABLE and quote:
        receipt = Said(kind="said", evidence_span_id=str(span_id), origin=cast(
            SaidOrigin, origin,
        ), said_at=said_at, quote=quote)
        if said_by and len(said_by) <= 160 and not any(ord(char) < 32 for char in said_by):
            return SaidReceipt(**receipt.model_dump(), said_by=said_by)
        return receipt
    return None


def hybrid(
    conn: DB, employee: UUID | None, question: str, vector: Sequence[float] | None, *,
    file_id: int | None = None, after: int | None = None, private_only: bool = False, work_keys: Sequence[str] = (),
) -> list[Verified]:
    if vector is not None and (len(vector) != 1024 or not all(
        math.isfinite(value) and abs(value) <= 65504 for value in vector
    ) or not any(vector)):
        raise ValueError("embedding must be a nonzero finite halfvec(1024)")
    # Require a whole code before ranking, including for redacted private matches.
    scope = None
    work_keys_q = None
    if work_keys:
        codes = "|".join(map(re.escape, work_keys))
        scope = rf"(?<![a-z0-9_./#-])(?:{codes})(?![a-z0-9_#-]|[./][a-z0-9_])"
        work_keys_q = " OR ".join(f'"{k.replace(chr(34), "")}"' for k in work_keys if k.strip()) or None
    escaped_like = (
        question.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    query_sql = _HYBRID_QUOTABLE if not private_only and is_restricted(conn) else _HYBRID
    params = {
        "scope": scope,
        "work_keys_q": work_keys_q,
        "like_pattern": f"%{escaped_like}%",
        "q": question, "employee": employee, "vector": str(list(vector)) if vector is not None else None,
        "file_id": file_id, "after": after, "private_only": private_only,
    }
    rows = conn.execute(query_sql, params).fetchall()
    if not rows and query_sql == _HYBRID and file_id is None and len(question.strip()) >= 3:
        # Match the lexical cutoff without changing the caller's session settings.
        with conn.transaction(force_rollback=True):
            conn.execute("SET LOCAL pg_trgm.word_similarity_threshold = 0.45")
            rows = conn.execute(_FUZZY, params).fetchall()
    results: list[Verified] = []
    for span, evidence, origin, date, raw, quote, certified, said_by in rows:
        citation = _said(span, evidence, origin, date, raw, quote, said_by)
        if citation is not None:
            message = ("The rule passage addresses this question." if certified else
                       "This source addresses part of the question." if raw else
                       "A company communication matched this question.")
            results.append(verified(message, citation, evidence, certified=certified))
    return results



_FILE_ORIGINS = ("workspace_doc", "clickup_doc_restricted", "uploaded_file_restricted")
_FILE_NAME = re.compile(r"[\w][\w .()-]{0,120}\.(?:pdf|docx?|xlsx?|pptx?|csv|txt|png|jpe?g)\b", re.I)


def is_restricted(conn: DB) -> bool:
    return conn.execute("SELECT current_user = 'oracle_ops'").fetchone() == (True,)


def private_matches(
    conn: DB, employee: UUID | None, question: str, vector: Sequence[float] | None,
    *, work_keys: Sequence[str] = (),
) -> list[Verified]:
    with ledger_access(conn):
        return hybrid(conn, employee, question, vector, private_only=True, work_keys=work_keys)


def resolve_file(conn: DB, employee: UUID | None, question: str) -> int | None:
    quoted = re.findall(r'["“]([^"”]{1,240})["”]', question)
    filenames = _FILE_NAME.findall(question)
    rows = conn.execute(
        """
        SELECT DISTINCT i.id
        FROM ops.evidence_item i
        CROSS JOIN LATERAL ops.evidence_access(i.id, %s) access
        JOIN LATERAL (
            SELECT raw_meta FROM ops.evidence_revision
            WHERE evidence_id = i.id AND erased_at IS NULL ORDER BY revision_no DESC LIMIT 1
        ) r ON true
        WHERE access.raw_display_allowed AND i.origin = ANY(%s)
          AND ((lower(i.external_id) = ANY(%s)
                 AND (i.origin <> 'workspace_doc' OR r.raw_meta ?| ARRAY['title', 'filename']))
               OR lower(r.raw_meta->>'title') = ANY(%s)
               OR EXISTS (SELECT FROM unnest(%s::text[]) names(name)
                          WHERE lower(r.raw_meta->>'filename') = name OR
                                right(name, length(r.raw_meta->>'filename') + 1)
                                    = ' ' || lower(r.raw_meta->>'filename')))
        LIMIT 2
        """, (employee, list(_FILE_ORIGINS), [key.lower() for key in [question, *quoted]],
              [key.lower() for key in [question, *quoted]],
              [key.lower() for key in [question, *quoted, *filenames]]),
    ).fetchall()
    return int(rows[0][0]) if len(rows) == 1 else None


def file_page(
    conn: DB, employee: UUID | None, file_id: int, after: int | None, limit: int,
) -> list[Verified]:
    rows = conn.execute(
        """
        SELECT s.id, i.origin, coalesce(s.said_at, r.recorded_at), s.span_text, s.said_by
        FROM ops.evidence_item i
        CROSS JOIN LATERAL ops.evidence_access(i.id, %s) access
        JOIN LATERAL (
            SELECT id, recorded_at, erased_at FROM ops.evidence_revision
            WHERE evidence_id = i.id ORDER BY revision_no DESC LIMIT 1
        ) r ON r.erased_at IS NULL
        JOIN ops.evidence_span s ON s.revision_id = r.id
        WHERE i.id = %s AND i.origin = ANY(%s) AND access.raw_display_allowed
          AND s.span_text IS NOT NULL
          AND (%s::bigint IS NULL OR (s.id > %s AND EXISTS (
            SELECT FROM ops.evidence_span previous WHERE previous.id = %s AND previous.revision_id = r.id
          )))
        ORDER BY s.id LIMIT %s
        """, (employee, file_id, list(_FILE_ORIGINS), after, after, after, limit),
    )
    return [
        verified("File passage.", citation, file_id)
        for span, origin, at, quote, speaker in rows
        if (citation := _said(span, file_id, origin, at, True, quote, speaker)) is not None
    ]


def span_receipt(conn: DB, employee: UUID | None, span_id: int) -> tuple[Citation, int] | None:
    row = conn.execute(
        """
        SELECT s.evidence_id, i.origin, coalesce(s.said_at, r.recorded_at),
               a.raw_display_allowed, CASE WHEN a.raw_display_allowed THEN s.span_text END,
               CASE WHEN a.raw_display_allowed THEN s.said_by END
        FROM ops.evidence_span s JOIN ops.evidence_item i ON i.id = s.evidence_id
        JOIN ops.evidence_revision r ON r.id = s.revision_id AND r.erased_at IS NULL
        CROSS JOIN LATERAL ops.evidence_access(i.id, %s) a
        WHERE s.id = %s AND a.usable_for_reasoning
        """, (employee, span_id),
    ).fetchone()
    if row is None and is_restricted(conn):
        # Restricted RLS excludes private spans. Fetch only the safe reference fields.
        with ledger_access(conn):
            row = conn.execute(
                """
                SELECT s.evidence_id, i.origin, coalesce(s.said_at, r.recorded_at), false, NULL, NULL
                FROM ops.evidence_span s JOIN ops.evidence_item i ON i.id = s.evidence_id
                JOIN ops.evidence_revision r ON r.id = s.revision_id AND r.erased_at IS NULL
                CROSS JOIN LATERAL ops.evidence_access(i.id, %s) a
                WHERE s.id = %s AND a.usable_for_reasoning AND NOT a.raw_display_allowed
                """, (employee, span_id),
            ).fetchone()
    if row is None:
        return None
    evidence, origin, date, raw, quote, said_by = row
    citation = _said(span_id, evidence, origin, date, raw, quote, said_by)
    return (citation, evidence) if citation is not None else None


def anchor(conn: DB, employee: UUID | None, key: str) -> int | None:
    """Register typed, company-wide system projections with the existing rights ledger."""
    with ledger_access(conn):
        row = conn.execute(
            """
            INSERT INTO ops.evidence_item (origin, external_id, visibility_scope)
            VALUES ('system_record', %s, 'company')
            ON CONFLICT (origin, external_id) DO NOTHING RETURNING id
            """, (key,),
        ).fetchone()
    if row is not None:
        return int(row[0])
    row = conn.execute(
        """
        SELECT i.id FROM ops.evidence_item i CROSS JOIN LATERAL ops.evidence_access(i.id, %s) a
        WHERE i.origin = 'system_record' AND i.external_id = %s AND a.raw_display_allowed
        """, (employee, key),
    ).fetchone()
    return int(row[0]) if row is not None else None


def event(conn: DB, employee: UUID | None, event_id: int) -> tuple[Verified, datetime] | None:
    row = conn.execute(
        """
        SELECT e.occurred_at, e.activity, e.evidence_span_id, e.basis,
               e.record_ref_json->>'connector', e.record_ref_json->>'source_event_id',
               e.record_ref_json->>'stage_name', e.record_ref_json->>'phase'
        FROM ops.event e WHERE e.id = %s AND e.basis IN ('recorded', 'said')
        """, (event_id,),
    ).fetchone()
    if row is None:
        return None
    at, activity, span, basis, connector, key, stage, phase = row
    if at is None:
        return None
    if span is not None:
        receipt = span_receipt(conn, employee, span)
        if receipt is None:
            return None
        underlying, evidence = receipt
        if isinstance(underlying, PrivateReference) or basis == "said":
            return verified("A source reported activity on this work.", underlying, evidence), at
    if basis != "recorded" or connector not in _SYSTEMS or not key:
        return None
    if span is None and connector in ("designflow", "coldlion"):
        registered = anchor(conn, employee, f"ops:event:{event_id}")
        if registered is None:
            return None
        evidence = registered
    elif span is None:
        # An unlinked ClickUp event has no approved space classification.
        return None
    finding = (
        f"{stage} {phase}." if stage in (*APPROVAL_STAGES, "Sample", "Group of Samples", "3D sampling")
        and phase in ("started", "completed", "cancelled") else
        f"{_SYSTEMS[connector]} recorded an event for this work."
    )
    if connector != "clickup" and activity and stage is None:
        finding = f"{activity.rstrip('.')}."
    return verified(finding, Recorded(
        kind="recorded", ops_evidence_id=str(evidence), system=_SYSTEMS[connector],
        record_key=key, occurred_at=at,
    ), evidence), at


def timeline(conn: DB, employee: UUID | None, nodes: tuple[int, ...], *, recent: bool = False) -> list[Verified]:
    if not nodes:
        return []
    with ledger_access(conn):
        ids = conn.execute(
            """
            SELECT e.id FROM ops.event e WHERE e.occurred_at IS NOT NULL
              AND e.record_ref_json->>'active' IS DISTINCT FROM 'false'
              AND EXISTS (SELECT FROM ops.event_subject s WHERE s.event_id = e.id AND s.node_id = ANY(%s))
              AND (e.basis IN ('said', 'recorded') AND e.evidence_span_id IS NOT NULL AND EXISTS (
                   SELECT FROM ops.evidence_access((SELECT evidence_id FROM ops.evidence_span WHERE id = e.evidence_span_id), %s) a
                   WHERE a.usable_for_reasoning
              ) OR e.evidence_span_id IS NULL AND e.basis = 'recorded'
                AND e.record_ref_json->>'connector' IN ('designflow', 'coldlion'))
            ORDER BY CASE WHEN %s THEN e.occurred_at END DESC,
                     e.occurred_at, e.id LIMIT 60
            """, (list(nodes), employee, recent),
        ).fetchall()
        # Event RLS hides passage-backed rows. Build receipts through the
        # employee-scoped evidence check while those event rows are readable.
        results = [result[0] for (event_id,) in ids if (result := event(conn, employee, event_id)) is not None]
    return list(reversed(results[:12])) if recent else results


def _graph_receipt(conn: DB, employee: UUID | None, ref: GraphCitation) -> tuple[Citation, int] | None:
    if ref.event_id is not None:
        result = event(conn, employee, ref.event_id)
        if result is not None:
            return Sentence.model_validate(result[0].sentence, from_attributes=True).citations[0], result[0].evidence_ids[0]
        span = conn.execute("SELECT evidence_span_id FROM ops.event WHERE id = %s", (ref.event_id,)).fetchone()
        if span and span[0] is not None:
            return span_receipt(conn, employee, span[0])
    if ref.evidence_span_id is not None:
        return span_receipt(conn, employee, ref.evidence_span_id)
    if ref.sheet_row_id is not None:
        row = conn.execute(
            """
            SELECT i.id, i.origin, r.as_of_date::timestamp AT TIME ZONE 'UTC',
                   r.origin_system, r.row_num
            FROM ops.sheet_row r JOIN ops.evidence_item i ON i.id = r.workbook_item_id
            CROSS JOIN LATERAL ops.evidence_access(i.id, %s) a
            WHERE r.id = %s AND r.row_status = 'final' AND a.raw_display_allowed
            """, (employee, ref.sheet_row_id),
        ).fetchone()
        if row and row[2] and row[3] in _SYSTEMS:
            return Recorded(kind="recorded", ops_evidence_id=str(row[0]), system=_SYSTEMS[row[3]],
                            record_key=f"Sheet row {row[4]}", occurred_at=row[2]), int(row[0])
    return None


def dependencies(
    conn: DB, employee: UUID | None, nodes: tuple[int, ...], slip: Decimal,
    *, projected_only: bool = False,
) -> list[Verified]:
    if employee is None:
        return []
    findings_by_step: dict[int, dict[tuple[int | None, str], Verified]] = {}
    for node in nodes:
        paths: dict[tuple[int, ...], list[tuple[Citation, int]]] = {(): []}
        for hop in blast_radius_bfs(conn, node, upstream_slip_days=slip, employee_id=employee):
            prior = paths.get(hop.edge_path[:-1])
            if prior is None:
                continue
            direct = [receipt for ref in hop.citations
                      if (receipt := _graph_receipt(conn, employee, ref)) is not None]
            if not direct:
                continue
            path = list(dict((receipt[0].model_dump_json(), receipt) for receipt in [*prior, *direct]).values())
            paths[hop.edge_path] = path
            # Descendants still need the receipts from paths omitted from the answer.
            if projected_only and hop.projected_slip is None:
                continue
            step = findings_by_step.setdefault(hop.hop, {})
            if len(step) < 60:
                identity, finding = _dependency_finding(conn, hop, path)
                step.setdefault((identity, finding.sentence.finding), finding)
    # Share the answer budget across steps, letting busy steps use spare slots.
    steps = (step.values() for step in findings_by_step.values())
    return [row for group in zip_longest(*steps) for row in group if row is not None][:60]


def _dependency_finding(
    conn: DB, hop: BlastRadiusHop, path: list[tuple[Citation, int]],
) -> tuple[int | None, Verified]:
    # The edge is visible, but a ClickUp task title can still be private.
    node = conn.execute(
        "SELECT CASE WHEN kind = 'clickup_task' THEN 'ClickUp task' ELSE display_name END, kind "
        "FROM ops.node WHERE id = %s", (hop.node_id,),
    ).fetchone()
    name = node[0] if node else "Dependent work"
    projection = (f"{hop.projected_slip:.2f} days of projected delay" if hop.projected_slip is not None
                  else "deadline not known")
    # Repeated undated order lines share a SKU summary. Keep each actual projection separate.
    identity = None if node and node[1] == "order_line" and hop.projected_slip is None else hop.node_id
    return identity, Verified(
        Sentence(finding=f"{name} at step {hop.hop}: {projection}.",
                 badge="Observed Practice", citations=[ref for ref, _ in path]),
        tuple(dict.fromkeys(evidence for _, evidence in path)),
    )


def obligations(
    conn: DB, employee: UUID | None, nodes: tuple[int, ...] = (), *, overdue: bool = False,
) -> list[Verified]:
    with ledger_access(conn):
        rows = conn.execute(
            """
            SELECT o.evidence_span_id, b.due_at, role.display_name, o.context_span_ids
            FROM ops.obligation_state b JOIN ops.observation o ON o.id = b.opening_observation_id
            JOIN ops.evidence_revision r ON r.id = o.revision_id AND r.erased_at IS NULL
            LEFT JOIN ops.node role ON role.id = b.owner_role_node_id
            CROSS JOIN LATERAL ops.evidence_access(o.evidence_id, %(employee)s) a
            WHERE a.usable_for_reasoning AND b.state = 'open_in_held_evidence'
              AND b.blind_verified AND b.alert_suppressed_reason IS NULL
              AND (NOT %(overdue)s OR b.due_at < now())
              AND (cardinality(%(nodes)s::bigint[]) = 0 OR b.confirmed_subject_node_ids && %(nodes)s)
              AND NOT EXISTS (
                  SELECT FROM unnest(o.context_span_ids) s(id)
                  CROSS JOIN LATERAL ops.evidence_access(ops.span_evidence_id(s.id), %(employee)s) access
                  WHERE access.usable_for_reasoning IS DISTINCT FROM true
              )
            ORDER BY b.due_at NULLS LAST, b.id LIMIT 60
            """, {"employee": employee, "overdue": overdue, "nodes": list(nodes)},
        ).fetchall()
    results = []
    for span, due, role, context in rows:
        receipt = span_receipt(conn, employee, span)
        if receipt is not None:
            context_receipts = [span_receipt(conn, employee, sid) for sid in sorted(set(context) - {span})]
            if any(ref is None for ref in context_receipts):
                continue
            finding = "An obligation is open in the records Oracle holds"
            if role:
                finding += f" for {role}"
            if due:
                finding += f", due {due.astimezone(_NEW_YORK):%b %d, %Y %I:%M %p %Z}"
            refs = [receipt, *(ref for ref in context_receipts if ref is not None)]
            results.append(Verified(Sentence(
                finding=f"{finding}.", badge="Observed Practice", citations=[ref for ref, _ in refs],
            ), tuple(dict.fromkeys(evidence for _, evidence in refs))))
    return results


@dataclass(frozen=True)
class StageFinding:
    verified: Verified
    subject_node: int | None
    days_lost: Decimal


def stage_findings(
    conn: DB, employee: UUID | None, kind: str, nodes: tuple[int, ...] = (),
    *, stage: str | None = None, today: bool = False,
) -> list[StageFinding]:
    rows = conn.execute(
        """
        WITH latest AS (
            SELECT id, cutoff_at FROM ops.calc_run
            WHERE calc_kind = 'stage_conformance'
            ORDER BY cutoff_at DESC, id DESC LIMIT 1
        )
        SELECT f.id, f.calc_run_id, f.subject_node_id, f.stage_name, f.sample_size,
               f.total_days_lost, f.median_actual_days, f.budget_days, f.detail_json->'coverage',
               v.display_name, l.display_name
        FROM latest r JOIN ops.finding f ON f.calc_run_id = r.id
        LEFT JOIN ops.node v ON v.id = (f.cohort_json->>'vendor_factory')::bigint
        LEFT JOIN ops.node l ON l.id = (f.cohort_json->>'licensor')::bigint
        WHERE f.finding_kind = %(kind)s AND f.sample_size > 0
          AND (%(stage)s::text IS NULL OR f.stage_name = %(stage)s)
          AND (cardinality(%(nodes)s::bigint[]) = 0 OR f.subject_node_id = ANY(%(nodes)s))
          AND (NOT %(today)s OR (r.cutoff_at AT TIME ZONE 'America/New_York')::date
                            = (now() AT TIME ZONE 'America/New_York')::date)
          AND EXISTS (
              SELECT FROM jsonb_array_elements_text(coalesce(
                  f.detail_json->'start_event_ids', jsonb_build_array(f.detail_json->'start_event_id')
              )) input(id)
              HAVING count(*) = f.sample_size
                 AND bool_and(EXISTS (
                     SELECT FROM ops.event start_event WHERE start_event.id = input.id::bigint
                       AND start_event.basis = 'recorded' AND start_event.evidence_span_id IS NULL
                       AND start_event.record_ref_json->>'connector' IN ('designflow', 'coldlion')
                       AND (NOT %(today)s OR NOT EXISTS (
                           SELECT FROM ops.event terminal
                           WHERE terminal.occurred_at >= start_event.occurred_at
                             AND terminal.record_ref_json->>'connector'
                                 = start_event.record_ref_json->>'connector'
                             AND terminal.record_ref_json->>'attempt_key'
                                 = start_event.record_ref_json->>'attempt_key'
                             AND terminal.record_ref_json->>'stage_name'
                                 = start_event.record_ref_json->>'stage_name'
                             AND terminal.record_ref_json->>'subject_node_id'
                                 = start_event.record_ref_json->>'subject_node_id'
                             AND terminal.record_ref_json->>'phase' IN ('completed', 'cancelled')
                       ))
                 ))
          )
        ORDER BY f.total_days_lost DESC, f.id LIMIT 60
        """, {"kind": kind, "stage": stage, "nodes": list(nodes), "today": today},
    ).fetchall()
    results: list[StageFinding] = []
    for finding_id, run, node, name, size, lost, actual, budget, coverage, vendor, licensor in rows:
        if name is None:
            continue
        try:
            window = Coverage.model_validate(coverage)
        except ValidationError:
            continue
        evidence = anchor(conn, employee, f"ops:finding:{finding_id}")
        if evidence is None:
            continue
        receipt = WorkedOut(kind="worked out", ops_evidence_id=str(evidence),
                            calc_run_id=str(run), cohort_n=size, coverage=window)
        if kind == "open_stage_overdue":
            finding = f"{name} is {lost:.2f} days past budget."
        else:
            cohort = ", ".join(part for part in
                               (f"vendor {vendor}" if vendor else "", f"Licensor {licensor}" if licensor else "")
                               if part)
            cohort_label = f" ({cohort})" if cohort else ""
            budget_label = f" against a {budget:.2f}-day budget" if budget is not None else ""
            finding = f"{name}{cohort_label}: median {actual:.2f} days{budget_label}, {lost:.2f} days lost."
        results.append(StageFinding(verified(finding, receipt, evidence), node, lost))
    return results


def misrouted(conn: DB, employee: UUID | None) -> list[Verified]:
    with ledger_access(conn):
        rows = conn.execute(
            """
            WITH usable AS (
                SELECT DISTINCT ON (r.id, o.evidence_id) r.id AS role_id, r.display_name,
                    o.evidence_span_id, o.evidence_id
                FROM ops.obligation_state b JOIN ops.observation o ON o.id = b.opening_observation_id
                JOIN ops.node r ON r.id = b.owner_role_node_id AND r.active
                CROSS JOIN LATERAL ops.evidence_access(o.evidence_id, %s) a
                WHERE b.role_fit = 'mismatch' AND a.usable_for_reasoning
                ORDER BY r.id, o.evidence_id, o.evidence_span_id
            )
            SELECT display_name, array_agg(evidence_span_id ORDER BY evidence_span_id)
            FROM usable GROUP BY role_id, display_name HAVING count(*) > 1
            ORDER BY count(*) DESC, role_id LIMIT 12
            """, (employee,),
        ).fetchall()
    results: list[Verified] = []
    for role, spans in rows:
        refs = [receipt for span in spans[:12] if (receipt := span_receipt(conn, employee, span)) is not None]
        if len(refs) < 2:
            continue
        results.append(Verified(Sentence(
            finding=f"Requests were repeatedly sent to the wrong role. Route similar requests to {role}.",
            badge="Observed Practice", citations=[citation for citation, _ in refs],
        ), tuple(evidence for _, evidence in refs)))
    return results


@dataclass(frozen=True)
class BeliefEvidence(Verified):
    corrected: bool


def visible_beliefs(
    conn: DB, employee: UUID | None, version: int | None = None, *,
    valid_as_of: datetime | None = None, known_as_of: datetime | None = None,
    question: str | None = None, nodes: tuple[int, ...] = (),
    exact_key_only: bool = False,
) -> list[tuple[int, BeliefEvidence]]:
    with ledger_access(conn):
        rows = conn.execute(
            """
            SELECT v.id, v.statement, s.id, v.correction_reason,
                   array_agg(m.evidence_span_id ORDER BY m.id),
                   array_agg(m.sheet_row_id ORDER BY m.id), array_agg(m.event_id ORDER BY m.id)
            FROM ops.claim_version v
            JOIN LATERAL (
                WITH RECURSIVE lineage AS (
                    SELECT v.id, v.replaces_claim_version_id, v.statement, 0 AS generation
                    UNION ALL
                    SELECT prior.id, prior.replaces_claim_version_id, prior.statement, l.generation + 1
                    FROM lineage l JOIN ops.claim_version prior ON prior.id = l.replaces_claim_version_id
                    WHERE prior.claim_id = v.claim_id AND l.generation < 32
                )
                SELECT id, statement FROM lineage
                WHERE EXISTS (SELECT FROM ops.support_set ss WHERE ss.claim_version_id = lineage.id)
                ORDER BY generation LIMIT 1
            ) source ON true
            JOIN ops.support_set s ON s.claim_version_id = source.id
            JOIN ops.claim c ON c.id = v.claim_id
            JOIN ops.support_set_member m ON m.support_set_id = s.id
            CROSS JOIN LATERAL ops.evidence_access(m.evidence_item_id, %(employee)s) a
            WHERE v.status <> 'blocked'
              AND tstzrange(v.known_from, v.known_to, '[)') @> coalesce(%(known)s::timestamptz, statement_timestamp())
              AND tstzrange(v.valid_from, v.valid_to, '[)') @> coalesce(%(valid)s::timestamptz, statement_timestamp())
              AND (%(q)s::text IS NULL OR (
                  ((NOT %(exact_key_only)s AND to_tsvector('pg_catalog.english', source.statement || ' ' || v.statement) @@
                       websearch_to_tsquery('pg_catalog.english', %(q)s))
                   OR lower(c.claim_key) = lower(%(q)s))
                  AND (cardinality(%(nodes)s::bigint[]) = 0 OR c.subject_node_id = ANY(%(nodes)s::bigint[]))
              ))
              AND s.status = 'active' AND ops.live_support_set(s.id)
              AND (%(version)s::bigint IS NULL OR v.id = %(version)s)
            GROUP BY v.id, s.id
            HAVING bool_and(a.raw_display_allowed OR m.evidence_item_id IS NULL)
            ORDER BY v.id, s.id LIMIT 60
            """, {"employee": employee, "version": version, "valid": valid_as_of, "known": known_as_of,
                   "q": question, "nodes": list(nodes), "exact_key_only": exact_key_only},
        ).fetchall()
    results: dict[int, BeliefEvidence] = {}
    for version_id, finding, _, reason, spans, sheets, events in rows:
        # Require the complete support set, with receipts for each witness.
        refs = [_graph_receipt(conn, employee, GraphCitation(*ref))
                for ref in zip(spans, sheets, events, strict=True)]
        if refs and all(ref is not None and not isinstance(ref[0], PrivateReference) for ref in refs):
            checked = [ref for ref in refs if ref is not None]
            results.setdefault(version_id, BeliefEvidence(Sentence(
                finding=f"{finding} Correction reason: {reason}" if reason else finding,
                badge="Observed Practice", citations=[ref for ref, _ in checked],
            ), tuple(evidence for _, evidence in checked), corrected=reason is not None))
    return list(results.items())



def dependency_list(conn: DB, employee: UUID | None, nodes: tuple[int, ...]) -> list[Verified]:
    if not nodes:
        return []
    rows = conn.execute(
        """
        SELECT e.id, e.slack_days, e.deadline_known,
               CASE WHEN n.kind = 'clickup_task' THEN 'ClickUp task' ELSE n.display_name END,
               array_agg(s.evidence_span_id ORDER BY s.id),
               array_agg(s.sheet_row_id ORDER BY s.id), array_agg(s.event_id ORDER BY s.id)
        FROM ops.edge e
        JOIN ops.node n ON n.id = CASE WHEN e.from_node_id = ANY(%(nodes)s)
                                        THEN e.to_node_id ELSE e.from_node_id END
        JOIN LATERAL ops.visible_edge_support(e.id, %(employee)s) s ON true
        WHERE (e.from_node_id = ANY(%(nodes)s) OR e.to_node_id = ANY(%(nodes)s))
          AND e.rel_type IN ('SUPPLIES', 'BLOCKS', 'HANDS_OFF_TO', 'FULFILLS',
                             'LINKED_BY_CUSTOMER_PO', 'DEPENDS_ON', 'REQUIRES_STAGE')
          AND e.status = 'current' AND e.stance <> 'proposal' AND e.known_to IS NULL
          AND e.valid_from <= now() AND (e.valid_to IS NULL OR now() < e.valid_to)
        GROUP BY e.id, n.id ORDER BY e.id LIMIT 60
        """, {"nodes": list(nodes), "employee": employee},
    ).fetchall()
    results: list[Verified] = []
    for _, slack, known, name, spans, sheets, events in rows:
        refs = [receipt for ref in zip(spans, sheets, events, strict=True)
                if (receipt := _graph_receipt(conn, employee, GraphCitation(*ref))) is not None]
        if refs:
            timing = f"{slack:.2f} days of schedule slack" if known else "deadline not known"
            results.append(Verified(Sentence(
                finding=f"{name}: {timing}.", badge="Observed Practice",
                citations=[ref for ref, _ in refs],
            ), tuple(evidence for _, evidence in refs)))
    return results

