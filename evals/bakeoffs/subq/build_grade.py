import json, os, sys, psycopg
from psycopg.rows import dict_row
from pathlib import Path
S = sys.argv[1]; items = json.load(open(S))
c = psycopg.connect(os.environ["DB"], row_factory=dict_row); c.execute("set transaction read only")
gt = Path("brain/prompts/grade.md").read_text()
res = c.execute("select results from cmap.eval_run order by created_at desc limit 1").fetchone()["results"]
n = 0
for r in res:
    if not r.get("answer_md"): continue
    row = c.execute("select expected_points from cmap.eval_question where question=%s limit 1", (r["question"],)).fetchone()
    if not row or not row["expected_points"]: continue
    items.append({"stage": "grade", "id": f"grade-{n}", "json": True, "prod_score": r.get("score"),
        "prompt": gt.replace("{{question}}", r["question"]).replace("{{points}}", json.dumps(row["expected_points"], ensure_ascii=False)).replace("{{answer}}", r["answer_md"])})
    n += 1
    if n == 10: break
json.dump(items, open(S, "w")); print("grade", n, "total", len(items))
