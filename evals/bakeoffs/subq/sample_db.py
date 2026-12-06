"""Open the dedicated bake-off reader with a read-only transaction."""
import os

import psycopg
from psycopg.rows import dict_row


def connect():
    conn = psycopg.connect(os.environ["BAKEOFF_READONLY_DB"], row_factory=dict_row)
    try:
        conn.execute("SET TRANSACTION READ ONLY")
        role = conn.execute("SELECT current_user AS name").fetchone()["name"]
        if role != "oracle_bakeoff_reader":
            raise ValueError("Expected the dedicated oracle_bakeoff_reader login")
        return conn
    except Exception:
        conn.close()
        raise
