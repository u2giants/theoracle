# Run a bake-off script with the session-level reader role set (pooler drops startup options).
import os, sys, runpy, psycopg
_orig = psycopg.connect
def _connect(*a, **k):
    c = _orig(*a, **k)
    c.autocommit = True
    c.execute("SET ROLE oracle_bakeoff_reader")
    c.autocommit = False
    return c
psycopg.connect = _connect
os.environ["BAKEOFF_READONLY_DB"] = os.environ["DBURL"]
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, ".")
script = sys.argv[2]; sys.argv = [script] + sys.argv[3:]
runpy.run_path(script, run_name="__main__")
