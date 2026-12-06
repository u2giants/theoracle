import json
import sys

sys.path.insert(0, ".")
from brain.eval.run import render_grade_prompt
from sample_db import connect


def grade_items(conn, limit=10):
    row = conn.execute(
        "SELECT results FROM cmap.eval_run ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    results = row["results"] if row else []
    if isinstance(results, str):
        results = json.loads(results)
    if not isinstance(results, list):
        raise ValueError("Expected an array of evaluation results")
    items = []
    for result in results:
        if not isinstance(result, dict) or result.get("error") is not None or result.get("abstention"):
            continue
        answer = result.get("answer_md")
        question = result.get("question")
        points = result.get("expected_points")
        if not isinstance(answer, str) or not answer.strip() or not isinstance(question, str) or not question.strip():
            continue
        if not isinstance(points, list) or not points:
            continue
        items.append({
            "stage": "grade", "id": f"grade-{len(items)}", "json": True,
            "prod_score": result.get("score"),
            "prompt": render_grade_prompt(question, points, answer),
        })
        if len(items) == limit:
            break
    return items


if __name__ == "__main__":
    path = sys.argv[1]
    with open(path) as src:
        items = [item for item in json.load(src) if item["stage"] != "grade"]
    with connect() as conn:
        grades = grade_items(conn)
    with open(path, "w") as dest:
        json.dump(items + grades, dest)
    print("grade", len(grades), "total", len(items) + len(grades))
