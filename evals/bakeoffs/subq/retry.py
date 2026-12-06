import json, os, sys, time, urllib.request, concurrent.futures as cf
S = sys.argv[1]; items = json.load(open(f"{S}/runs.json"))
def savant(it):
    b = {"model": "subq-savant-1.4", "messages": [{"role": "user", "content": it["prompt"]}], "reasoning_effort": "low", "max_tokens": 16000}
    if it["json"]: b["response_format"] = {"type": "json_object"}
    req = urllib.request.Request("https://api.subq.ai/v1/chat/completions", json.dumps(b).encode(), {"Authorization": f"Bearer {os.environ['SQ']}", "Content-Type": "application/json"})
    t = time.time(); last = None
    for i in range(3):
        try:
            r = json.load(urllib.request.urlopen(req, timeout=900))
            return {"out": r["choices"][0]["message"].get("content"), "usage": r.get("usage"), "secs": time.time() - t}
        except Exception as e:
            last = f"{e} {getattr(e,'read',lambda:b'')()[:200]!r}"; time.sleep(20)
    return {"error": last, "secs": time.time() - t}
todo = [it for it in items if "error" in it["savant"]]
print("retrying", len(todo), flush=True)
with cf.ThreadPoolExecutor(2) as ex:
    for n, (it, r) in enumerate(zip(todo, ex.map(savant, todo)), 1):
        it["savant"] = r; print(n, it["id"], "err" if "error" in r else round(r["secs"]), flush=True)
        json.dump(items, open(f"{S}/runs.json", "w"))
print("left", sum(1 for it in items if "error" in it["savant"]))
