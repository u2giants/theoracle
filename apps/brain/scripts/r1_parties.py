"""R1 (#768) operator runner: collect parties, profile them, read exchanges.

Connects in transaction mode (port 6543) per AGENTS.md. Usage:
  python scripts/r1_parties.py schema|collect|profile [N]|read <origin> <thread_key>...|coverage
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import psycopg

# Never the session pooler (AGENTS.md): brain's own pool reads this too.
os.environ["DATABASE_URL"] = os.environ["DATABASE_URL"].replace(":5432/", ":6543/")

from brain.resolve import exchanges, parties, understanding


def connect() -> psycopg.Connection:
    url = os.environ["DATABASE_URL"].replace(":5432/", ":6543/")
    conn = psycopg.connect(url, prepare_threshold=None)
    conn.execute("SET statement_timeout = '15min'")
    return conn


COVERAGE = """
SELECT side, count(*) AS people,
       count(*) FILTER (WHERE role <> '' AND role_basis IN ('directory','evidence','directory+evidence','corrected')) AS with_role,
       count(*) FILTER (WHERE job_context <> '') AS with_job_context,
       count(*) FILTER (WHERE role_basis = 'unknown') AS open_for_owner
FROM cmap.party GROUP BY side ORDER BY side
"""


def main(argv: list[str]) -> None:
    cmd = argv[0]
    with connect() as conn:
        if cmd == "schema":
            for name in ("083_party_roles_and_exchange_readings.sql", "084_r1_corrections_and_stage_timing.sql", "085_party_aliases.sql"):
                conn.execute((Path(__file__).parents[1] / "brain/sql" / name).read_text())
            conn.commit()
        elif cmd == "collect":
            print(parties.collect_parties(conn))
            conn.commit()
        elif cmd == "profile":
            print(parties.profile_parties(conn, limit=int(argv[1]) if len(argv) > 1 else None, workers=int(argv[2]) if len(argv) > 2 else 4))
        elif cmd == "reprofile-open":
            limit = int(argv[1]) if len(argv) > 1 else None
            workers = int(argv[2]) if len(argv) > 2 else 4
            conn.execute(
                "UPDATE cmap.party SET profiled_at = NULL WHERE side IN ('internal','external','unknown') "
                "AND (role_basis = 'unknown' OR confidence < 0.5) AND role_basis <> 'corrected'"
            )
            conn.commit()
            print(parties.profile_parties(conn, limit=limit, workers=workers))
        elif cmd == "sync":
            limit = int(argv[1]) if len(argv) > 1 else None
            workers = int(argv[2]) if len(argv) > 2 else 4
            print(parties.collect_parties(conn))
            conn.commit()
            print(parties.profile_parties(conn, limit=limit, workers=workers))
        elif cmd == "read":
            pairs = list(zip(argv[1::2], argv[2::2], strict=True))
            print(exchanges.read_threads(conn, pairs))
        elif cmd == "reset-outsiders":
            # Readings that made outside-domain people POP staff are redone.
            n = conn.execute(
                "UPDATE cmap.party SET side='external', organization=split_part(identity_key,'@',2), "
                "role='', job_context='', role_basis='unknown', confidence=0, open_question='', profiled_at=NULL "
                "WHERE identity_key LIKE 'email:%%' AND employee_id IS NULL AND role_basis NOT LIKE 'directory%%' "
                "AND identity_key !~ '@(popcre\\.com|edgeho\\.me)$' AND (side='internal' OR organization ILIKE 'pop%%')"
            ).rowcount
            conn.commit()
            print({"reset": n})
        elif cmd == "reread":
            # Re-read every thread already read, in parallel, after a reader fix.
            from concurrent.futures import ThreadPoolExecutor

            threads = conn.execute("SELECT DISTINCT origin, thread_key FROM cmap.exchange_reading").fetchall()

            def one(pair: tuple[str, str]) -> dict[str, int]:
                with connect() as c:
                    return exchanges.read_threads(c, [pair])

            totals: dict[str, int] = {}
            with ThreadPoolExecutor(max_workers=int(argv[1]) if len(argv) > 1 else 10) as pool:
                for result in pool.map(one, threads):
                    for k, v in result.items():
                        totals[k] = totals.get(k, 0) + v
            print(totals)
        elif cmd == "timing":
            print(understanding.stage_timing(conn, understanding.designflow_plan_rows()))
        elif cmd == "correct":
            # correct <party|exchange> <key> <field> <new value> [reason]
            print(understanding.record_correction(
                conn, kind=argv[1], key=argv[2], field=argv[3], new_value=argv[4],
                reason=argv[5] if len(argv) > 5 else "", corrected_by="operator"))
        elif cmd == "coverage":
            for row in conn.execute(COVERAGE).fetchall():
                print(row)
            print(json.dumps(exchanges.mismatch_findings(conn), default=str)[:2000])


if __name__ == "__main__":
    main(sys.argv[1:])
