"""Benchmark 2–6 hop SQL traversal under parallel readers on disposable Postgres."""

import argparse
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import TupleRow

from ops.db import connect
from ops.graph_store import Citation, SupportRef, record_edge
from ops.migrate import migrate
from ops.traversal import blast_radius_bfs


def _seed(conn: Connection[TupleRow], fanout: int) -> tuple[int, list[int], int]:
    run_id = str(uuid4())
    event = conn.execute(
        """INSERT INTO ops.event (activity, basis, record_ref_json)
           VALUES ('Synthetic factory schedule', 'recorded', jsonb_build_object('run', %s::text))
           RETURNING id""",
        (run_id,),
    ).fetchone()
    assert event is not None
    event_id = int(event[0])
    supports = [SupportRef(run_id, Citation(event_id=event_id))]
    nodes = conn.execute(
        """INSERT INTO ops.node (kind, display_name, active)
           SELECT 'vendor_factory', 'Synthetic factory', true
           UNION ALL
           SELECT kind, 'Synthetic work ' || branch || '/' || depth,
                  kind <> 'sales_order' OR branch %% 4 <> 0
           FROM generate_series(1, %s) branch
           CROSS JOIN (VALUES (1, 'production_po'), (2, 'sales_order'), (3, 'shipment'),
                            (4, 'shipment'), (5, 'shipment'), (6, 'shipment')) AS p(depth, kind)
           ORDER BY 2 RETURNING id, kind, display_name""",
        (fanout,),
    ).fetchall()
    nodes_by_position = {str(name): int(node) for node, _, name in nodes}
    start = nodes_by_position["Synthetic factory"]
    for branch in range(1, fanout + 1):
        ids = [nodes_by_position[f"Synthetic work {branch}/{depth}"] for depth in range(1, 7)]
        production, order, shipment, *remaining = ids
        record_edge(conn, start, "SUPPLIES", production, supports=supports,
                    deadline_known=True, slack_days=12 if branch % 7 == 0 else 1)
        record_edge(conn, production, "LINKED_BY_CUSTOMER_PO", order, supports=supports,
                    deadline_known=True, slack_days=1)
        record_edge(conn, shipment, "FULFILLS", order, supports=supports,
                    deadline_known=branch % 11 != 0, slack_days=1)
        for src, dst in zip([shipment, *remaining[:-1]], remaining, strict=True):
            record_edge(conn, src, "BLOCKS", dst, supports=supports,
                        deadline_known=True, slack_days=1)
    return start, list(nodes_by_position.values()), event_id


def _sample_worker(
    dsn: str, start: int, employee_id: UUID, hops: int, rounds: int, expected: int,
) -> list[float]:
    with connect(dsn) as conn:
        timings = []
        for _ in range(rounds):
            began = perf_counter()
            hits = blast_radius_bfs(
                conn, start, upstream_slip_days=10, employee_id=employee_id, max_hops=hops
            )
            timings.append((perf_counter() - began) * 1000)
            if sum(hit.hop == hops for hit in hits) != expected:
                raise RuntimeError(f"benchmark returned an unexpected path count at hop {hops}")
        return timings


def _percentile(ordered: list[float], fraction: float) -> float:
    return round(ordered[math.ceil(len(ordered) * fraction) - 1], 2)


def benchmark(dsn: str, *, fanout: int, workers: int, rounds: int) -> dict[int, dict[str, float]]:
    settings = conninfo_to_dict(dsn)
    if settings.get("host") not in {"127.0.0.1", "localhost", "::1"} or settings.get("dbname") != "test_db":
        raise ValueError("synthetic fixture requires a local disposable test_db")
    if fanout < 1 or workers < 2 or rounds < 1:
        raise ValueError("benchmark requires positive fanout and rounds, and at least two workers")
    migrate(dsn)
    with connect(dsn) as conn:
        start, node_ids, event_id = _seed(conn, fanout)

    result = {}
    employee_id = uuid4()
    exposed = sum(branch % 4 != 0 and branch % 7 != 0 for branch in range(1, fanout + 1))
    try:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            for hops in range(2, 7):
                futures = [
                    executor.submit(_sample_worker, dsn, start, employee_id, hops, rounds, exposed)
                    for _ in range(workers)
                ]
                ordered = sorted(value for future in futures for value in future.result())
                result[hops] = {
                    f"p{int(p * 100)}_ms": _percentile(ordered, p) for p in (0.50, 0.95, 0.99)
                }
    finally:
        with connect(dsn) as conn:
            conn.execute("DELETE FROM ops.node WHERE id = ANY(%s)", (node_ids,))
            conn.execute("DELETE FROM ops.event WHERE id = %s", (event_id,))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fanout", type=int, default=200)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=20, help="queries per worker per hop depth")
    args = parser.parse_args()
    dsn = os.getenv("BRAIN_TEST_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not dsn:
        parser.error("a disposable test database is required")
    print(json.dumps(benchmark(dsn, fanout=args.fanout, workers=args.workers, rounds=args.rounds), indent=2))


if __name__ == "__main__":
    main()
