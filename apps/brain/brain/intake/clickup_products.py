"""Publish observed PIM product identity without creating historical task events."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from psycopg.types.json import Jsonb

from brain.intake.clickup_projection import SOURCE_ORIGIN
from brain.intake.retract import lock_intake_source_changes

PIM_SCOPE = "pop-pim"
QUALIFIER = "verified_pim_product_identity"


def publish_products(
    conn: Any, observed_at: datetime, rows: list[tuple[str, str, str | None]]
) -> dict[str, int]:
    """Publish an exact, current crosswalk once. Caller commits the whole batch."""
    counts = dict.fromkeys(
        (
            "accepted",
            "unchanged",
            "missing_subject",
            "suppressed",
            "ambiguous",
            "conflicting",
        ),
        0,
    )
    tasks = Counter(task for task, _, _ in rows)
    products = Counter(product for _, product, _ in rows)
    offered = []
    observed = observed_at.astimezone(UTC).isoformat()
    for task, product, code in rows:
        if tasks[task] != 1 or products[product] != 1:
            counts["conflicting"] += 1
            continue
        seed = f"pim-clickup-identity:{product}"
        evidence = json.dumps(
            {
                "source": "pim.product",
                "id": product,
                "code": code,
                "clickup_task_id": task,
                "observed_at": observed,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        offered.append(
            {
                "task_id": task,
                "target": f"product:{product}",
                "code": code,
                "source_id": str(uuid5(NAMESPACE_URL, seed)),
                "chunk_id": str(uuid5(NAMESPACE_URL, f"{seed}:chunk")),
                "digest": hashlib.sha256(seed.encode()).hexdigest(),
                "quote": evidence,
                "bytes": len(evidence.encode()),
            }
        )
    if not offered:
        return counts

    lock_intake_source_changes(conn)
    facts = conn.execute(
        """
        SELECT x.task_id, cap.suppressed, scopes.names, old.id IS NOT NULL,
               old.retracted_at IS NOT NULL, product.object_key IS NOT NULL,
               link.from_key, (link.quote::jsonb)->>'code', link.retracted_at IS NOT NULL,
               EXISTS (
                 SELECT 1 FROM cmap.process_object_link other
                 JOIN cmap.source active ON active.id = other.source_id AND active.retracted_at IS NULL
                 WHERE other.from_scope = ANY(scopes.names) AND other.from_type = 'task'
                   AND other.from_key = x.task_id AND other.to_scope = %(pim_scope)s
                   AND other.qualifier = %(qualifier)s AND other.retracted_at IS NULL
                   AND other.to_key <> x.target AND (other.valid_to IS NULL OR other.valid_to > now())
               )
        FROM jsonb_to_recordset(%(rows)s) AS x(task_id text, target text, source_id uuid)
        LEFT JOIN cmap.clickup_process_capture cap ON cap.task_id = x.task_id
        LEFT JOIN cmap.source old ON old.id = x.source_id
        LEFT JOIN cmap.process_object product ON product.scope_key = %(pim_scope)s
          AND product.object_type = 'other' AND product.object_key = x.target
        LEFT JOIN LATERAL (
          SELECT array_agg(DISTINCT eo.scope_key ORDER BY eo.scope_key) AS names
          FROM cmap.process_event_object eo
          JOIN cmap.process_event e ON e.id = eo.event_id AND e.retracted_at IS NULL
          JOIN cmap.source s ON s.id = e.source_id AND s.retracted_at IS NULL
          WHERE eo.object_type = 'task' AND eo.qualifier = 'subject'
            AND eo.object_key = x.task_id AND e.origin = 'clickup'
            AND e.source_id = cap.source_id
        ) scopes ON true
        LEFT JOIN LATERAL (
          SELECT l.from_key, l.quote, l.retracted_at
          FROM cmap.process_object_link l WHERE l.source_id = old.id
            AND l.qualifier = %(qualifier)s
          ORDER BY l.valid_from DESC NULLS LAST LIMIT 1
        ) link ON true
        """,
        {"rows": Jsonb(offered), "pim_scope": PIM_SCOPE, "qualifier": QUALIFIER},
    ).fetchall()
    by_task = {row["task_id"]: row for row in offered}
    accepted = []
    for (
        task,
        suppressed,
        scopes,
        old,
        old_retracted,
        target,
        prior_task,
        prior_code,
        prior_retracted,
        other_target,
    ) in facts:
        row = by_task[task]
        if suppressed or old_retracted or prior_retracted or (target and not old):
            counts["suppressed"] += 1
        elif not scopes:
            counts["missing_subject"] += 1
        elif len(scopes) != 1:
            counts["ambiguous"] += 1
        elif prior_task == task and prior_code == row["code"]:
            counts["unchanged"] += 1
        elif old or other_target:
            counts["conflicting"] += 1
        else:
            accepted.append({**row, "task_scope": scopes[0]})

    if not accepted:
        return counts
    args = {
        "rows": Jsonb(accepted),
        "pim_scope": PIM_SCOPE,
        "qualifier": QUALIFIER,
        "source_origin": SOURCE_ORIGIN,
        "observed_at": observed_at,
    }
    conn.execute(
        """
        INSERT INTO cmap.source (id, kind, title, storage_path, sha256, bytes, origin,
          external_ref, read_state, ingest_tier, map_eligible)
        SELECT source_id, 'text', 'PIM product identity evidence', '', digest, bytes,
          %(source_origin)s, target, 'read', 'rag_only', true
        FROM jsonb_to_recordset(%(rows)s) AS x(source_id uuid, digest text, bytes bigint, target text)
        """,
        args,
    )
    conn.execute(
        """
        INSERT INTO cmap.chunk (id, source_id, ordinal, locator, text, token_count)
        SELECT chunk_id, source_id, 0, jsonb_build_object('table', 'pim.product'), quote, 0
        FROM jsonb_to_recordset(%(rows)s) AS x(chunk_id uuid, source_id uuid, quote text)
        """,
        args,
    )
    conn.execute(
        """
        INSERT INTO cmap.process_object (scope_key, object_type, object_key)
        SELECT %(pim_scope)s, 'other', target
        FROM jsonb_to_recordset(%(rows)s) AS x(target text)
        """,
        args,
    )
    counts["accepted"] = conn.execute(
        """
        INSERT INTO cmap.process_object_link (from_scope, from_type, from_key, to_scope,
          to_type, to_key, qualifier, source_row_key, quote, source_id, chunk_id, valid_from)
        SELECT task_scope, 'task', task_id, %(pim_scope)s, 'other', target, %(qualifier)s, target,
          quote, source_id, chunk_id, %(observed_at)s
        FROM jsonb_to_recordset(%(rows)s) AS x(
          task_scope text, task_id text, target text, quote text, source_id uuid, chunk_id uuid
        )
        """,
        args,
    ).rowcount
    return counts


def current_products(conn: Any, task_id: str) -> list[dict[str, Any]]:
    """Traverse verified current identities without implying historical product state."""
    rows = conn.execute(
        """
        SELECT (l.quote::jsonb)->>'id', (l.quote::jsonb)->>'code', l.valid_from
        FROM cmap.process_object_link l
        JOIN cmap.source s ON s.id = l.source_id AND s.retracted_at IS NULL
        JOIN cmap.clickup_process_capture cap ON cap.task_id = l.from_key AND NOT cap.suppressed
        WHERE l.from_type = 'task' AND l.from_key = %(task)s AND l.to_scope = %(pim_scope)s
          AND l.qualifier = %(qualifier)s AND l.retracted_at IS NULL
          AND l.valid_from <= now() AND (l.valid_to IS NULL OR l.valid_to > now())
          AND EXISTS (
            SELECT 1 FROM cmap.process_event_object eo
            JOIN cmap.process_event e ON e.id = eo.event_id AND e.retracted_at IS NULL
            WHERE eo.scope_key = l.from_scope AND eo.object_type = 'task'
              AND eo.object_key = cap.task_id AND eo.qualifier = 'subject'
              AND e.source_id = cap.source_id AND e.origin = 'clickup'
          )
        ORDER BY l.to_key
        """,
        {"task": task_id, "pim_scope": PIM_SCOPE, "qualifier": QUALIFIER},
    ).fetchall()
    return [
        {
            "product_id": product,
            "product_code": code,
            "observed_at": seen.isoformat(),
            "sku": None,
        }
        for product, code, seen in rows
    ]
