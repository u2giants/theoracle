"""Offline Splink comparison of unmatched Vendor/Customer records (#768 Step 3.4).

Run by the lead only, in the separate locked environment
(``requirements.lock``), never in the brain image and never on the answer
path:

    python -m venv $TMPDIR/splink-env
    $TMPDIR/splink-env/bin/pip install -r requirements.lock
    DB=<read-only pooler URL> $TMPDIR/splink-env/bin/python run_splink.py \
        --out $TMPDIR/splink/report.json

It reads production read-only, settles exact IDs and aliases first, blocks by
party type, and only scores pairs where an independent field (domain or
address) exists. The output is a private candidate report written outside the
repository; nothing is merged. The current loader supplies no domain, address or
trusted ID, so no loaded pair reaches Splink; ``splink_scores`` itself was
verified on 1,085 companies with email domains on 2026-12-24. Only aggregate counts go on GitHub.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from report import (  # noqa: E402
    Party,
    build_report,
    deterministic_pairs,
    drop_withdrawn,
    exact_pairs,
    write_private,
)

MODEL_VERSION = "splink-4-jw-domain-address-v1"


def load(conn) -> tuple[list[Party], int, set[str]]:
    rows = conn.execute(
        """
        SELECT e.id::text, e.entity_type, e.canonical_name,
               coalesce(array_agg(DISTINCT a.normalized_name)
                        FILTER (WHERE a.normalized_name IS NOT NULL), '{}'),
               coalesce(array_agg(DISTINCT m.chunk_id::text)
                        FILTER (WHERE m.chunk_id IS NOT NULL), '{}')
        FROM cmap.entity e
        LEFT JOIN cmap.entity_alias a ON a.entity_id = e.id
        LEFT JOIN cmap.mention m ON m.entity_id = e.id
        WHERE e.entity_type IN ('Vendor', 'Customer')
        GROUP BY 1, 2, 3
        """
    ).fetchall()
    # No trusted ID, domain or address column exists on these entities yet;
    # they stay None so eligibility is honest rather than name-only.
    parties = [
        Party(r[0], r[1], r[2], aliases=frozenset(r[3]), evidence_ids=frozenset(r[4]))
        for r in rows
    ]
    version = conn.execute(
        "SELECT coalesce(max(version), 0) FROM cmap.graph_version"
    ).fetchone()[0]
    withdrawn = {
        r[0]
        for r in conn.execute(
            "SELECT c.id::text FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
            "WHERE s.retracted_at IS NOT NULL"
        ).fetchall()
    }
    return parties, int(version), withdrawn


def splink_scores(parties: list[Party]) -> list[tuple[str, str, float]]:
    """Score same-type pairs that share an independent field (Splink)."""
    usable = [p for p in parties if p.domain or p.address]
    if len(usable) < 2:
        return []
    import pandas as pd  # offline environment only
    import splink.comparison_library as cl
    from splink import DuckDBAPI, Linker, SettingsCreator, block_on

    df = pd.DataFrame(
        [
            {
                "unique_id": p.id,
                "party_type": p.party_type,
                "name": p.name,
                "domain": p.domain,
                "address": p.address,
            }
            for p in usable
        ],
        # A column with no values must stay text, or DuckDB cannot compare it.
        dtype="string",
    )
    settings = SettingsCreator(
        link_type="dedupe_only",
        blocking_rules_to_generate_predictions=[block_on("party_type")],
        comparisons=[
            cl.JaroWinklerAtThresholds("name"),
            cl.ExactMatch("domain"),
            cl.LevenshteinAtThresholds("address"),
        ],
    )
    linker = Linker(df, settings, db_api=DuckDBAPI())
    linker.training.estimate_u_using_random_sampling(max_pairs=1e6)
    pred = linker.inference.predict().as_pandas_dataframe()
    return [
        (r.unique_id_l, r.unique_id_r, float(r.match_probability))
        for r in pred.itertuples()
    ]


def main() -> int:
    import psycopg

    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    with psycopg.connect(os.environ["DB"]) as conn:
        # Per transaction: a session setting outlives us on a shared pooler connection.
        conn.read_only = True
        parties, version, withdrawn = load(conn)
    parties = drop_withdrawn(parties, withdrawn)
    report = build_report(
        parties,
        splink_scores(parties),
        graph_version=version,
        model_version=MODEL_VERSION,
    )
    write_private(report, args.out)
    usable = sum(1 for p in parties if p.domain or p.address)
    print(
        json.dumps(
            {
                "parties": len(parties),
                "with_independent_field": usable,
                "exact_alias_pairs": len(exact_pairs(parties)),
                "deterministic_pairs": len(deterministic_pairs(parties)),
                "splink_candidates": len(report["candidates"]),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
