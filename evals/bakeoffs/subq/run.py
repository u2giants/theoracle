import json, os, sys, time, urllib.request, concurrent.futures as cf
sys.path.insert(0, "."); from brain.intake.gate import _gate_decision_questions
S = sys.argv[1]; items = json.load(open(f"{S}/items.json"))
def post(url, key, body, timeout=240):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    t = time.time(); last = None
    for i in range(2):
        try: return json.load(urllib.request.urlopen(req, timeout=timeout)), time.time() - t
        except Exception as e:
            last = f"{e} {getattr(e,'read',lambda:b'')()[:300]!r}"; time.sleep(5 * (i + 1))
    return {"error": last}, time.time() - t
def chat(url, key, model, it, extra):
    b = {"model": model, "messages": [{"role": "user", "content": it["prompt"]}], **extra}
    if it["json"]: b["response_format"] = {"type": "json_object"}
    r, dt = post(url, key, b)
    if "error" in r: return {"error": r["error"], "secs": dt}
    return {"out": r["choices"][0]["message"].get("content"), "usage": r.get("usage"), "secs": dt}
OA = ("https://api.openai.com/v1/chat/completions", os.environ["OA"])
GLM = ("https://api.z.ai/api/coding/paas/v4/chat/completions", os.environ["GLM"])
SQ = ("https://api.subq.ai/v1/chat/completions", os.environ["SQ"])
def incumbent(it):
    if it["stage"] == "flat": return "glm-5.3-flash", chat(*GLM, "glm-5.3-flash", it, {"max_tokens": 8000})
    return "gpt-6-luna", chat(*OA, "gpt-6-luna", it, {"max_completion_tokens": 16000})
def savant(it): return chat(*SQ, "subq-savant-1.4", it, {"reasoning_effort": "low", "max_tokens": 16000})
def snap(it):
    r, dt = post("https://api.subq.ai/v1/systemone", os.environ["SQ"], {"model": "subq-snap-1.2", "state": it["snap_state"], "questions": _gate_decision_questions()})
    return {"error": r["error"], "secs": dt} if "error" in r else {"out": json.dumps(r.get("answers")), "usage": r.get("usage"), "secs": dt}
jobs = []
with cf.ThreadPoolExecutor(12) as ex:
    for it in items:
        jobs.append((it, "incumbent", ex.submit(incumbent, it)))
        jobs.append((it, "savant", ex.submit(savant, it)))
        if it["stage"] == "intake_gate": jobs.append((it, "snap", ex.submit(snap, it)))
    done = 0
    for it, who, f in jobs:
        r = f.result(); done += 1
        print("done", done, "/", len(jobs), it["id"], who, flush=True)
        if who == "incumbent": it["incumbent_model"], r = r
        it[who] = r
        if done % 10 == 0: json.dump(items, open(f"{S}/runs.partial.json", "w"))
json.dump(items, open(f"{S}/runs.json", "w"))
from collections import defaultdict
agg = defaultdict(lambda: defaultdict(list))
for it in items:
    for who in ("incumbent", "savant", "snap"):
        if who in it: agg[it["stage"]][who].append(it[who])
for st, d in agg.items():
    print(st, {w: (sum(1 for x in v if "error" in x), round(sum(x["secs"] for x in v)/len(v),1)) for w, v in d.items()})
print("first errors:", [ (it["id"], w, it[w]["error"][:200]) for it in items for w in ("incumbent","savant","snap") if w in it and "error" in it[w]][:6])
